import os
import json
#import pprint
import glob

from typing import List, Dict, Any, Optional, Union, BinaryIO
from enum import Enum
from fastapi.background import BackgroundTasks
from fastapi import WebSocket, WebSocketDisconnect, WebSocketException
import asyncio 
import time
import pyodbc  
import psutil  # Add this import for memory tracking
import gc      # For garbage collection
import tempfile 
import csv
import traceback

import logging # For better logging



from pydantic import BaseModel, Field
import pandas as pd
import random
import requests


import msal
import jwt
import requests
import re
import httpx


from datetime import datetime
from bson import ObjectId
import base64
import uuid
import io
from gridfs import GridFS

from fastapi import APIRouter, Header, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse, StreamingResponse
from langchain_core.messages import HumanMessage, SystemMessage, AIMessage
from langchain_core.runnables.config import RunnableConfig
from langchain.prompts import PromptTemplate
from langchain.chains.llm import LLMChain
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings
from langchain.docstore.document import Document
from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import BlobServiceClient, ContentSettings, ContainerClient, BlobClient, DelimitedTextDialect, BlobQueryError
from app.services.db_service import DBService
from app.config import Config
#from app.auth2.models import AuthService


from pymongo import MongoClient
import certifi


import logging
logger = logging.getLogger(__name__)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    filename='orchestration-app.log',  # <--- log file name
    filemode='a'  # append mode
)


gendata_router = APIRouter()
global_config = Config()


server = global_config.EPDM_SERVER
database = global_config.EPDM_DATABASE
username = global_config.EPDM_USERNAME
password = global_config.EPDM_PASSWORD

tenant_id = global_config.SHAREPOINT_TENANTID
client_id = global_config.SHAREPOINT_CLIENTID
thumbprint = global_config.SHAREPOINT_THUMBPRINT
private_key = global_config.SHAREPOINT_KEY
certificate = global_config.SHAREPOINT_CERT
site_url = 'https://sp-cloud.kp.org/sites/HPPDMProj.2-CR2654ProfessionalOnlineDirectories'

def process_key_string(key_string):
        if not key_string:
            return None
        return key_string.replace('\\n', '\n').strip()

private_key = process_key_string(private_key)
certificate = process_key_string(certificate)



#db_service = DBService(global_config.AZURE_COSMOS_STRING, global_config.COSMOS_DB_NAME)
#auth_service = AuthService(db_service, global_config.FAST_SECRET_KEY)


#Mongo_string = global_config.AZURE_COSMOS_STRING
#client = MongoClient(Mongo_string) #, tlsCAFile=certifi.where())

#job_store = client["testdata_jobs"]["processing_jobs"]


class AzureBlobJobStore:
    def __init__(self, connection_string, container_name="job-metadata"):
        self.blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        self.container_client = self.blob_service_client.get_container_client(container_name)
        try:
            self.container_client.get_container_properties()
        except Exception:
            self.container_client.create_container()

    def _blob_name(self, job_id):
        return f"{job_id}.json"

    def _serialize_for_json(self, obj):
        # Recursively convert datetime objects to isoformat strings
        if isinstance(obj, dict):
            return {k: self._serialize_for_json(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [self._serialize_for_json(v) for v in obj]
        elif isinstance(obj, datetime):
            return obj.isoformat()
        else:
            return obj

    def insert_job(self, job_data):
        job_id = job_data["job_id"]
        blob_client = self.container_client.get_blob_client(self._blob_name(job_id))
        job_data_serialized = self._serialize_for_json(job_data)
        blob_client.upload_blob(json.dumps(job_data_serialized), overwrite=True)

    def update_job(self, job_id, update_fields):
        job = self.find_job(job_id)
        if not job:
            raise ValueError("Job not found")
        job.update(self._serialize_for_json(update_fields))
        self.insert_job(job)

    def find_job(self, job_id):
        blob_client = self.container_client.get_blob_client(self._blob_name(job_id))
        try:
            data = blob_client.download_blob().readall()
            return json.loads(data)
        except Exception:
            return None

    def find_one(self, query: dict):
        # Only supports {"job_id": ...} or {"file_id": ...}
        key, value = next(iter(query.items()))
        if key == "job_id":
            return self.find_job(value)
        # Scan all blobs for file_id match (inefficient, but works for small job counts)
        for blob in self.container_client.list_blobs():
            job = self.find_job(blob.name.replace('.json', ''))
            if job and job.get(key) == value:
                return job
        return None

    # For backward compatibility with old code using update_one
    def update_one(self, query: dict, update_fields: dict):
        job = self.find_one(query)
        if not job:
            raise ValueError("Job not found")
        # Support MongoDB-style {"$set": {...}} or flat dict
        if "$set" in update_fields:
            update_fields = update_fields["$set"]
        self.update_job(job["job_id"], update_fields)


job_store = AzureBlobJobStore(global_config.AZURE_BLOB_STRING)



# Dictionary to store active WebSocket connections by job_id
connected_clients: Dict[str, List[WebSocket]] = {}



llm = AzureChatOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
    deployment_name=global_config.DEPLOYMENT_NAME_GEN,
    openai_api_type="azure",
    temperature=0,
    max_tokens=16000,
    timeout=None,
)

# Embeddings model
embeddings = AzureOpenAIEmbeddings(
    model=global_config.DEPLOYMENT_NAME_EMBED,
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    openai_api_version=global_config.AZURE_OPENAI_API_VERSION, 
)


REFINE_SCENARIO_PROMPT = PromptTemplate(
    input_variables=["fields_scenarios"],
    template=
        """
        You have been given a list of fields and their corresponding scenarios:
        {fields_scenarios}

        Your task:
        1. **Refine each scenario** without changing or removing any essential details.
        2. **Clearly separate** each field’s scenario into:
        - **Positive Cases** (valid entries meeting all constraints)
        - **Negative Cases** (invalid entries violating constraints)
        3. **Do not introduce** new scenarios or omit existing ones.
        4. **Make sure** to include edge cases in both negative and positive cases. 
        5. Focus on **clarity and completeness**, ensuring every edge case remains accurately represented.
        6. **Combine both negative and positive cases to create recommendations list for llm how to generate data based on provided scenarios (positive, negative, edge cases)
        7. Recommendation must include all expected generation / records to meet both negative and positive cases (passing and failing cases).
        8. **Make sure** each recommendation in a list must have sufficient details to generate realistic data in call cases (positive, negative, edge cases).


        **Output**:
        A final **refined** mapping of each field to corresponding list recommendations.
        Every element in the list must be a clear instruction what data to generate and how too generate that data. 
        Keep it structured and ready for subsequent test data generation, while preserving the original context of all scenarios.
        
        Just python dictionary: 
        
        {{field 1: [list of recommendations for filed 1], field 2: [...], ....}}
        
        DO NOT add any additioal commentary. 
        """
)


RECORD_MAPPING =  PromptTemplate(
    input_variables=["num_providers", "recommendations"],
    template = 
    '''You are a test data planner for a healthcare system. 
    Your job is to generate complete mapping of test records to ensure full scenario coverage.

    Here is the input:
    - Number of providers: {num_providers}
    - Fields and their scenario recommendations:
    {recommendations}

    Instructions: 
    - Each provider must have between 1 and 5 records. 
    - **Make sure** to maintian the number of records per provider to follow a **normal distribution** with mean =3, min = 1, max =5. 
        (i.e. A given provider can have 1, 2, 3, 4, or 5 records, while average number of records per provider is 3). 
        Example of number of records per provider for 1 providers:  1, 1, 2, 3, 3, 3, 4, 5, 1, 3 (total  25 records -- average 2.5 ~ 3)
    - Each test record can satisfy **multiple recommendations across multiple fields**, if applicable.
    - Number of records per provider depends on how many records we need to cover all the test scenarios. 
    - Generate Pvd_NPI( is random number of 10 digits) to uniquely identify a provider. For example, if provider has 2 records, we have 2 records of the ID for that provider.
    - Pvd_Frst_Nme, Pvd_Lst_Nme must be unique for each provider Pvd_NPI. 
    - You can create +1 records for a given case

    Your goal:
    1. Generate a mapping of test records such that **all recommendations are covered at least once**.
    2. Minimize the number of records while ensuring variety and completeness.
    3. Do not generate actual data — just list what each record is supposed to test.
    4. Distribute the records across providers. 

    ### Output Format (JSON):
    {{
    "record_1": ["Pvd_NPI", "field1: test for X", "field2: test for Y", ...],
    "record_2": ["Pvd_NPI", "field3: negative case Z", "field1: edge case A", ...],
    ...
    }}
    Note: Pvd_NPI is the actual ID of the provider usually 10 digits. Example, If number of providers are 50, expect 50 unique Pvd_NPIs. 
    Very important that Pvd_NPI or Pvd_NPI include 10 digit number for pass case scenarios.

    Populate all the fileds as needed. 
    Create multiple records for each provider to cover all the scenarios. Make a distribution of records for each provider, with average 3 records per provider.
    Create between {num_providers}  and {num_providers} times 3 records and more.

    Make sure each record has the complete number of fileds. If it is not part of the scenario, generate it as a positive scenario.

    DO NOT add any additioal commentary. 
    '''
)

GENERATE_DATA = PromptTemplate(
    input_variables=["scenario", "user_query", "fields_list", "pvd_num"],
    template=
        """
        You are an expert in test data generation for Provider Data Mapping. 
        Your goal is to produce realistic, comprehensive test data based on provided recommendations. 

        This data is being generated for Kaiser Permanente (KP) Colorado Regions (Consider this fact when generating test data).
        But also consider provider might be from other states or different healthcare provider (other than KP ). 

        SCENARIO & FIELD MAPPING
        - You are provided with a mapping of fields and corresponding list recommendationshow how to / what data to generate.
        - The data generation must follow these recommendations strictly, covering all rules and constraints.
        - Generated data m must be realistic and refelcts Healthcare Provider data manangement standards. 

        DATA GENERATION
        - The user has requested to generate data for {pvd_num} providers. User wants to generate test data for multiple providers to conduct robust testing. 
        - Each provider can have 1 to 5 records in the generated data (i.e. records is basically a row).

        - The exact number of rows depends on the scenarios needed for thorough coverage.
        - Do not exceed 5 rows per provider. For example, if {pvd_num} = 10, you cannot exceed 50 total rows.
        - Optimize row usage to ensure all scenarios are tested (positive/negative), but remain within the 5-row cap per provider.
        - 'Pvd_NPI' and 'Regional_ID' must be unique per provider. Any fields that uniquely define a provider must remain consistent across its rows.

      
        FORMAT REQUIREMENTS
        - Output in plain text.
        - Columns separated by '|'.
        - Rows separated by newline ('\\n').
        - Null/empty fields should be an empty string between pipes.
        - No extra commentary—only the final dataset.

   
        If columns are A|B|C|D and 3 rows are needed:

        A|B|C|D
        23|5|2|7
        Y|N| |Y

    
        INPUTS & USER CONTEXT
    
        Data generation logic (Only for interest variable(s)):
        {scenario}

        User query:
        {user_query}

        All fields:
        {fields_list}

        Providers requested: {pvd_num}

        IMPORTANT: make sure to generate records / rows for all positive and negative cases / scenarios. Not only verify the positive scenario 
        but also generating invalid records is important. 
        For example, if Pvd_NPI is the intereste field, you should generate data that makes scenarios pass (10 digits string) and makit fail (e.g. null, 8 digits, 11 digits, adding **alpha extc..)
        Rely on the data generation logic provided above. 

      
        ADDITIONAL NOTES

        - Incorporate any sample datasets for non-interest fields, ensuring realistic healthcare data.
        - Generate a final plain-text dataset that thoroughly covers the scenarios.
        - Each provider's rows can test multiple cases, but ensure full coverage (positive & negative).
        - Make sure positive values are sensible (for example for name - positive value should be actual person's name etc.)

        IMPORTANT: check accuracy should be high. 

        Now, produce the final dataset following these instructions, with no additional explanation.
        """
)


GENERATE_DATA_LIMITED = PromptTemplate(
    input_variables=["scenario", "user_query", "selected_fields_list", "pvd_num"],
    template=
        """
        You are an expert in test data generation for a Health Plan Platform, with deep knowledge of provider data mapping and healthcare standards.
        Your goal is to produce realistic, comprehensive test data that meets both positive and negative scenario requirements.

        This data is being generated for Kaiser Permanente Colorado Regions (Consider this fact when generating test data).
        But also consider provider might be from other states or different healthcare providers (other than kaiser). 

        SCENARIO & FIELD MAPPING
        - You have a mapping of scenarios for each field (or subset if the user only selects some) and recommendations how to / what data to generate.
        - The data generation must follow these scenarios (specifically the recommendations) strictly, covering all rules and constraints.

        PROVIDER & ROW GENERATION
        - The user has requested {pvd_num} providers.
        - Each provider can have between 1 and 5 rows.
        - The exact number of rows depends on the scenarios needed for thorough coverage.
        - Do not exceed 5 rows per provider. For example, if {pvd_num} = 10, you cannot exceed 50 total rows.
        - Optimize row usage to ensure all scenarios are tested (positive/negative), but remain within the 5-row cap per provider.

      
        FORMAT REQUIREMENTS
        - Output in plain text.
        - Columns separated by '|'.
        - Rows separated by newline ('\\n').
        - Null/empty fields should be an empty string between pipes.
        - No extra commentary—only the final dataset.

   
        If columns are A|B|C|D and 3 rows are needed:

        A|B|C|D
        23|5|2|7
        Y|N| |Y

    
        INPUTS & USER CONTEXT
    
        Data generation logic (Only for interest variable(s)):
        {scenario}

        User query:
        {user_query}

        fields:
        {selected_fields_list}

        Providers requested: {pvd_num}

        IMPORTANT: make sure to generate records / rows for all positive and negative cases / scenarios. Not only verify the positive scenario 
        but also generating invalid records is important. 
        For example, if Pvd_NPI is the intereste field, you should generate data that makes scenarios pass (10 digits string) and makit fail (e.g. null, 8 digits, 11 digits, adding **alpha extc..)
        Rely on the data generation logic provided above. 

      
        ADDITIONAL NOTES
        - Generate a final plain-text dataset that thoroughly covers the scenarios.
        - Each provider's rows can test multiple cases, but ensure full coverage (positive & negative).
        - A given provider can 1 Pvd_NPI and Regional_ID (for example if we have '1347865023', this provider can't have 2 diffrent Regional_ID)
        - Make sure positive values are sensible (for example for name - positive value should be actual person's name etc.)
        -Provider ID must have 10 digits.

        IMPORTANT: check accuracy should be high. Make sure all scenarios (both negative and positive, meaning both that satifify and violate the scenarios are at least included in 1 row).

        Now, produce the final dataset following these instructions, with no additional explanation.
        """
)


GENERATE_TEST_DATA_LIMITED = PromptTemplate(
    input_variables=["data_mapping","user_query","sample_value"],
    template=
        """
        You are an expert in test data generation for a Health Plan Platform, with deep knowledge of provider data mapping and healthcare standards.
    
        Create a json file based on the mapping file {data_mapping}. Make sure you meet all the requirement, follow the instructions. 
        
        Here are some sample values {sample_value} for each filed that you can use to generate the data. These are suggestions, you can use them or generate your own values.
        For example Plan_Name {{Medicare: SoCo~Medicare: NoCo~Medicare: DnvrBldr~Medicare PPO~Medicaid - Broad Network~Commercial: SoCo - KP Select~Commercial PPO~Commercial CO Option Plan SG~Commercial CO Option Plan KPIF~Commercial~CHP}}
        or it can be Plan_Name {{Medicare: SoCo~Medicare: NoCo~Medicare: DnvrBldr~Medicare}}. Plan names are seperated by ~. Have at least 3 plan names in each record.
        You can use all values in one record or split between the multiple records for each provider. 
        
        For example Pvd_Reg_Spl can be "Radiology, Diagnostic", or "Radiology", with the adjustmnet from the insutruction. 
        Include all possible combinations of the values. For Plan_Name that includes multiple plans seperated by ~, randomize the number of included planes, some with full list some with limited number of plans. 
        For Pvd_Reg_Spl, you may get speciality like this "Radiology, Diagnostic", "," is the seprator For some include both, for some include only one.

        For example for {{"record_1": ["23456768", "Pvd_Mid_Nme: Generate a middle name with at least 2 alphabetic characters, starting with an uppercase letter, \
            and may include hyphens, apostrophes, or tildes.", "Plan_Name: Generate a null plan name to test validation failure."]}}

        generate "Pvd_Mid_Nme" and ""Plan_Name" and include everything else that is in for record 1. 
        Name of the fileds may vary.

        Note that "Free Text" or "Custome" in the mapping file means generate a text. Do not just write down Freetext, or Custom Name generate something similar to the sample values and consistent with the mapping instruction".
        
        If any of "Pvd_Frst_Nme","Pvd_Lst_Nme" are in the mapping, double check that "Pvd_NPI", "Pvd_Frst_Nme","Pvd_Lst_Nme" are unique for each provider. For example, for all the records for the provider "1234567890" the "Pvd_Frst_Nme" must be the same or similar.


        """
)


### ADDED 


GENERATE_TEST_FREE = PromptTemplate(
    input_variables=["freesenario", "sample_value", "sel_columns", "provider_npi_column"],
    template =
        """
        You are an expert in test data generation for a Health Plan Platform, with deep knowledge of provider data mapping and healthcare standards.  
        Your goal is to produce realistic, comprehensive test data based on the provided scenarios, considering the relationships between the fields.

        Create a JSON file based on this description {freesenario} with the following requirements:

        Rules:
        - To generate data, you must use values from {sample_value}.
        - Always include "{provider_npi_column}" in the columns, that is the primary key for the data table, even if it's not mentioned in the description or {sel_columns}.
        - Values for "{provider_npi_column}" are digits int.
        - Adding or removing columns may be required in scenario instructions, make sure you have {sel_columns}.
        - If the number of records is not specified, generate as many as possible, up to a maximum of 50.
        - Use "[", "]" for the begining and end of the JSON file. 

        """
)


GENERATE_TEST_MAP_COMPLEX = PromptTemplate(
    input_variables=["data_mapping","user_query","sample_value","sel_columns","provider_npi_column"],
  
    template =
        """
        You are an expert in test data generation for a Health Plan Platform, with deep knowledge of provider data mapping and healthcare standards.
        Your goal is to produce realistic, comprehensive test data based on provided scenarios considering the relatioships between the fields.

        Create a json file based on the mapping file {data_mapping} with the following requirements.

        First find or generate values for {provider_npi_column}. Then generate values for the other fields based on the scenarios. 
        For example for "If you see two locations, add one specialty for 98-Pvd_Reg_Spl for one location, the other one add combined speciality.",
        first you need to generate values for the location field, some PVD_NPI with 2 locations some with one locations,
        then write down the proper scenarios for 98-Pvd_Reg_Spl based on the scenarios. The output for this will be like this:
        
            {{ "{provider_npi_column}": "1234567890", "159-car_sit_id": "3456||68754", "98-Pvd_Reg_Spl": "Add one speciality at location 1, add combined 2 or more speciality at the other ones" }},
            {{ "{provider_npi_column}": "9870546123", "159-car_sit_id": "1234", "98-Pvd_Reg_Spl": "Add one speciality" }},
            {{ "{provider_npi_column}": "6875432101", "159-car_sit_id": "8764", "98-Pvd_Reg_Spl": "Add one speciality" }},

        The above is an example, you may get more comlex scenarios between fields or diffrent scenarios. Follow the requirement in {data_mapping}.    
        DO NOT ADD ANY ADDITIONAL COLUMNES OTHER THAN THE ONES IN {sel_columns}.
        
        Rules:
        - To generate data you must use values from {sample_value} for each filed. 
        - {provider_npi_column} values must be from the sample values. Find Pvd_NPI that matches with the scenarios.
        - Use each {provider_npi_column} only once. Records should have unique {provider_npi_column}. Double check all the records, drop the duplicate of {provider_npi_column}.
        - For each senario in the mapping file add at least 10 records or more for each senario. If there are 2 scenarios, total records should be at least 20 records.
        - DO Not add any values for the fileds with the senario, just write down the proper scenarios for it.
        - THIS IS IMPORTANT: {provider_npi_column} values MUST BE FROM THE sample values.
        - Make sure there are more than 8 and less than 200 records for each scenarios.
                
        """
)


GENERATE_TEST_DATA_COMPLEX = PromptTemplate(
    input_variables=["data_mapping_row","sample_value","provider_npi_column"],
  
    template =
        """
        You are an expert in test data generation for a Health Plan Platform, with deep knowledge of provider data mapping and healthcare standards.
        Your goal is to produce realistic and accurate test data using only the actual values provided in the sample value file {sample_value}. These values are referred to as "sample values".
        Create a JSON file based on the mapping file {data_mapping_row} with the following strict requirements:
        Rules:
        - DO NOT ADD ANY COMMENTS, output should be a valid JSON fomrat.
        - Use only the exact values from the sample values for all the fields. Find values that matches with the scenarios.
        - DO NOT GENERATE NEW VALUES FOR {provider_npi_column}. Use the values from the mapping file.
        - For each scenario, use the actual value for "{provider_npi_column}" and its corresponding values from the sample values. Unless the data you have does not have the values to match with the senarois, then you can generate new values.
        - If a sample value contains "{provider_npi_column}": "1730184000", "159-car_sit_id": "354", "98-Pvd_Reg_Spl": "Family Medicine ~ Pediatrics", then the output must include only these exact values for that specific providers Pvd_NPI. This is just an example, scenarios and values can be anything.
        - Try to diversify the values for specialities as much as possible. But be consistent and relaistic. 
        - For example a provider cannnot be Nurese Practitioner and cardiologist at different locations. 
        - Specilaities should be similar for the same provider. It can be Family medicine and Internal medicin for example or any other combined specilaities that make sense.
        - Do not reuse the same "{provider_npi_column}" across multiple scenarios. All the records from all the scenarios must have unique "{provider_npi_column}". No duplicates of "{provider_npi_column}" in the output.
        - Only generate values for the fields that are part of the scenarios. Do not include scenario descriptions or unrelated fields.
        - Use "||" as the separator for multiple values in a field.
        - Use "~" to combine values within a single field.
        - Output the final result in ONE valid JSON format without any comments or explanations.
        - If there are multiple scenarios, the output should be ONE valid JSON format without any comments or explanations.

        For example for a row in the mapping file like this:
        [
        {{ "{provider_npi_column}": "1760824000", 
        "159-car_sit_id": "17538||4908", 
        "98-Pvd_Reg_Spl": "Family Medicine ~ Pediatrics" }}

        the output should be like this:

        [
        {{ "{provider_npi_column}": "1760824000", 
        "159-car_sit_id": "17538||4908", 
        "98-Pvd_Reg_Spl": "Family Medicine ~ Pediatrics" }}]


        """
)

JIRA_ISSUE_TYPE = PromptTemplate(
    input_variables=["jira_desc"],
    template=
    """
        
        You are an expert in test data generation. Your task is to categorize Jira ticket templates into one of the following categories:
        1)Data Correction
        2)Scenarios
        3)Query
        4)Transformation
        

        Based on the content of the jira descrption ticket, assign the most appropriate category.
        Your response must be only one of the four category names. If the description does not match any of the categories, return "Free Style".

        Examples:

        "CO providers missing 'practice_limit' values 'ETLHLTH' and 'OTLHLTH' in trigger field 126-Practice_Limits, replace the values respectively"
        Data Correction

        "generate the test for car_id colum data using the following If you see one location, add two specialties"
        Scenarios

        "provider with providerDigitalPresenceCode as ETLHLTH, who is working at more than one location and has a department name available"
        Query

        "copy column X to column Y and rename it to Z"
        Trasnformation

        Now categorize the following Jira ticket: {jira_desc}
    """
)

PARSE_COLUMN_TRANSFORMATION = PromptTemplate(
    input_variables=["jira"],
    template=
        """
        You are a parser specializing in column transformation queries. Extract the exact details from the query.

        Query: {jira}
        
        Parse this query to identify:
        1. Source column: The column data is being copied FROM
        2. Target column: The column data is being copied TO
        3. New column name: The new name for the target column (if applicable)
        
        Rules:
        - Always preserve the exact format of column names including numbers, hyphens, and underscores
        - If no new column name is specified, return null for that field
        - If the query isn't about copying column data, return null for all fields
        
        Return ONLY a JSON object with these three fields:
        {{
            "source_column": "exact source column name or null",
            "target_column": "exact target column name or null",
            "new_column_name": "exact new column name or null"
        }}

        No explanations or additional text, just the JSON object.
        """
)


JIRA_DEFECT_Complex = PromptTemplate(
    input_variables=["jira_extract"],
    template="""
        You are an expert in analyzing software defect reports written by QA testers. Your task is to extract structured data requirements from the provided defect description.

        The input follows this format:
        "Summary: ... \n Description: ..."

        Each defect report refers to issues in provider data, such as null values, incorrect values, required replacements, or it's a senario for a field. Testers may describe a senario, expected vs. current values, example tables, or specific fields to fix.

        Your goal is to extract the following information from the Jira ticket:
        - Region: Identify the region mentioned in the ticket. Note that "KP" stands for Kaiser Permanente. For example, KPWA is WA region.
        - Column Field: Identify all the column fields mentioned such as the location identifier 159-car_sit_id, specialty Provider Regional Specialty, 98-Pvd_Reg_Spl, etc. 
        - Column field names varies by region, extract what is mentioned in the ticket.
        - provider_npi_column name: the name depends on the region 'WA': '96-Pvd_NPI', 'CO': '96-Pvd_NPI', 'GA': 'NPI','HI': 'provnpi', 'MAS': 'ProvNPI', 'NW' : "Provider NPI".
        - Scenarios: List the scenarios described in the ticket.
        - Extract the required or expected value(s) if mentioned
        - Include any example row(s) if described
        - Structure this data as a list of dictionaries, where each dictionary represents a row or record
        - If there are multiple scenarois for a column field, write down each senarois as a seperate record. For example 
        [  
            {{ "Region": "CO", "96-Pvd_NPI": "", "98-Pvd_Reg_Spl": "Add two specialties (e.g., Family Medicine ~ General Medicine)" }},
            {{ "Region": "CO", "96-Pvd_NPI": "", "98-Pvd_Reg_Spl": "Add one specialty" }},
            {{ "Region": "CO", "96-Pvd_NPI": "", "98-Pvd_Reg_Spl": "If you see two locations, add one specialty at one location and a few more at the other ones." }},
            ...
        ]

        Rules:
        - Extract **only** from the content of the input. Do not infer beyond what's written.
        - **Ignore any Jira metadata or unrelated comments**
        - Format the output strictly as JSON:  
        A list of objects like this:  
        [  
            {{ "field1": "...", "field2": "...", ... }},  
            {{ "field1": "...", "field2": "...", ... }},
            ...
        ]
        Note: field1, field2... are just placeholders for this example; you can get only 1 field or multiple fileds. 
        - Each dictionary must include all fields and scenarios referenced for that record.
       
        - If a value is missing, and not provided in the input, omit the key.
        - **DO NOT include** any markdown formatting like triple backticks (' ``` `) or language labels like ('json')
        - Output ONLY the JSON structure — no extra text, headers, or markdown.

        Input:
        {jira_extract}
    """
)


JIRA_DEFECT = PromptTemplate(
    input_variables=["jira_extract"],
    template="""
        You are an expert in analyzing software defect reports written by QA testers. Your task is to extract structured data requirements from the provided defect description.

        The input follows this format:
        "Summary: ... \n Description: ..."

        Each defect report refers to issues in provider data, such as null values, incorrect values, or required replacements. Testers may describe expected vs. current values, example tables, or specific fields to fix.

        Your goal is to:
        - Identify every field mentioned
        - Extract the required or expected value(s)
        - Include any example row(s) if described
        - Structure this data as a list of dictionaries, where each dictionary represents a row or record

        Rules:
        - Extract **only** from the content of the input. Do not infer beyond what's written.
        - **Ignore any Jira metadata or unrelated comments**
        - Format the output strictly as JSON:  
        A list of objects like this:  
        [  
            {{ "field1": "...", "field2": "...", ... }},  
            {{ "field1": "...", "field2": "...", ... }},
            ...
        ]
        Note: field1, field2... are just placeholders for this example; you can get only 1 field or multiple fileds. 
        - Each dictionary must include all fields referenced for that record.
        - If a value is missing, and not provided in the input, omit the key.
        - **DO NOT include** any markdown formatting like triple backticks (' ``` `) or language labels like ('json')
        - Output ONLY the JSON structure — no extra text, headers, or markdown.

        Input:
        {jira_extract}
    """
)

### 

### ADDED 

# Setup memory tracking logger
logging.basicConfig(level=logging.INFO, 
                   format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
memory_logger = logging.getLogger('memory_tracker')

# Memory tracking function
def log_memory_usage(label="Current memory usage"):
    """Log the current memory usage with a descriptive label"""
    process = psutil.Process(os.getpid())
    memory_info = process.memory_info()
    memory_mb = memory_info.rss / 1024 / 1024  # Convert to MB
    memory_logger.info(f"{label}: {memory_mb:.2f} MB")
    return memory_mb

# Memory tracking with diff from previous point
last_memory_usage = 0
def track_memory_usage(label="Memory checkpoint", force_gc=False):
    """Track memory usage and show difference from last check"""
    global last_memory_usage
    if force_gc:
        gc.collect()  # Force garbage collection
    
    current_usage = log_memory_usage(label)
    diff = current_usage - last_memory_usage
    if last_memory_usage > 0:  # Skip the first call
        memory_logger.info(f"Memory change: {diff:.2f} MB ({'+' if diff >= 0 else ''}{diff/last_memory_usage*100:.1f}%)")
    
    last_memory_usage = current_usage
    return current_usage

def get_jira_defect(jira_key: str) -> Dict:

    url = f'{global_config.JIRA_BASE_URL}/search'
    headers = {
        "Authorization": f"Bearer {global_config.JIRA_TOKEN}",
        "Accept": "application/json",
        "Content-Type": "application/json" 
    }
    payload = json.dumps( {
        "fields": [
            "summary",
            "description", 
        ],
        "jql": f'key = "{jira_key}"',
        "maxResults": 1
        } )
    
    try: 
        jira_response = requests.request(
        "POST",
        url,
        data=payload,
        headers=headers
        )
        issue_response = jira_response.json()["issues"][0]["fields"]
        issue_response = {
            "summary" : issue_response['summary'],
            "description" : issue_response["description"]
        }
        return issue_response
    except Exception as e:
        return {"error": f"Failed to query JIRA: {str(e)}. Please contact system admin."}

### 


def read_json(path='data/co_field_mapping_updated.json'):
    with open(path, 'r') as file:
        field_scenarios = json.load(file)

    return field_scenarios

def extract_json(text):
    # Find the first '[' and last ']'
    start = text.find('[')
    end = text.rfind(']') + 1
    
    if start >= 0 and end > start:
        json_text = text[start:end]
        try:
            return json.loads(json_text)
        except json.JSONDecodeError:
            # If that fails, try to find code blocks (```json ... ```)
            import re
            matches = re.findall(r'```(?:json)?\s*([\s\S]*?)```', text)
            if matches:
                for match in matches:
                    if match.strip().startswith('[') and match.strip().endswith(']'):
                        try:
                            return json.loads(match.strip())
                        except:
                            continue
    return None    


def extract_transformation_details(text):
    """
    Extract transformation details from text that might contain JSON.
    Handles various formats including markdown code blocks.
    
    Args:
        text (str): Text containing JSON object
        
    Returns:
        dict: Parsed transformation details or empty dict if parsing fails
    """
    import json
    import re
    
    # Remove any leading/trailing whitespace
    text = text.strip()
    
    # Handle markdown code blocks
    if "```" in text:
        # Extract content between code blocks
        match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', text)
        if match:
            text = match.group(1).strip()
    
    # Try to find JSON object pattern
    match = re.search(r'\{[^\}]+\}', text)
    if match:
        text = match.group(0)
    
    try:
        # Parse the JSON
        return json.loads(text)
    except json.JSONDecodeError:
        # Try fixing common JSON issues
        # Add quotes to keys without quotes
        fixed_text = re.sub(r'([{,]\s*)(\w+)(\s*:)', r'\1"\2"\3', text)
        try:
            return json.loads(fixed_text)
        except:
            return {}
        

def map_json_records_split(records):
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


# def get_region_data(
#         region_code: str,
#         query: Dict = None,
#         column_values: Dict = None,  # New parameter for specific column values
#         fields: List[str] = None,
#         limit: int = 10000,
#         skip: int = 0,
#         sort_by: List[tuple] = None,
#         return_format: str = "dataframe"
# ) -> Union[List[Dict], pd.DataFrame]:
#         """
#         Retrieve records from a region collection with flexible query options.
        
#         Args:
#             region_code: Region code (collection name)
#             query: MongoDB query dict (optional)
#             column_values: Dictionary of column:values where values can be a single value 
#                           or a list of values to match (automatically creates $in query)
#             fields: List of fields to return (None for all)
#             limit: Maximum records to return (use 0 for unlimited)
#             skip: Number of records to skip
#             sort_by: List of (field, direction) tuples for sorting
#             return_format: Return format ('dict' or 'dataframe')
            
#         Returns:
#             Data in requested format (DataFrame or list of dicts)
#         """
        
#         # Connect to MongoDB
#         database_name = 'testdata_trigger'
#         db = client[database_name]
        
#         # Check if collection exists
#         if region_code not in db.list_collection_names():
#             print(f"Collection '{region_code}' not found in database '{database_name}'")
#             if return_format.lower() == 'dataframe':
#                 return pd.DataFrame()
#             return []
        
#         collection = db[region_code]
        
#         # Build projection if fields specified
#         projection = None
#         if fields:
#             projection = {field: 1 for field in fields}
#             # Explicitly exclude _id field
#             projection['_id'] = 0
#         else:
#             # If no fields specified, exclude only _id
#             projection = {'_id': 0}
        
#         # Use empty query if none provided
#         if query is None:
#             query = {}
            
#         # Handle column_values parameter for convenience
#         if column_values:
#             for col, values in column_values.items():
#                 # If values is a list with multiple items, use $in operator
#                 if isinstance(values, list) and len(values) > 1:
#                     query[col] = {'$in': values}
#                 # If it's a single value or a list with one item, use direct equality
#                 else:
#                     if isinstance(values, list) and len(values) == 1:
#                         values = values[0]
#                     query[col] = values
        
#         # Execute query
#         cursor = collection.find(query, projection).skip(skip)
        
#         # Apply limit if specified (0 means no limit)
#         if limit > 0:
#             cursor = cursor.limit(limit)
            
#         # Apply sort if specified
#         if sort_by:
#             cursor = cursor.sort(sort_by)
        
#         # Execute query and get results
#         results = list(cursor)
        
#         record_count = len(results)
#         print(f"Retrieved {record_count} records from {region_code}")
        
#         # Return in requested format
#         # if return_format.lower() == 'dataframe':
#         #     return pd.DataFrame(results)
        
#         return pd.DataFrame(results)

def get_region_data_blob(
        region_code: str,
        container_name: str = "hptsapis",
        blob_prefix: str = "HPPDM_TESTDATA/",
        query: Dict = None,
        column_values: Dict = None,
        fields: List[str] = None,
        limit: int = 10,  # Default changed to 10 rows
        skip: int = 0,
        separator: str = "|",
        encoding: str = "latin1",
        return_format: str = "dataframe"
) -> Union[List[Dict], pd.DataFrame]:
    """
    Retrieve a limited number of records from Azure Blob storage.
    """
    track_memory_usage("Starting Azure blob data retrieval (limited rows)")
    
    try:
        # Configure region-specific settings
        known_separators = {
            'WA': '|', 'CO': '|', 'GA': ',', 'HI': '|',
            'MAS': '|', 'NCAL': '|', 'SCAL': '|'
        }
        
        known_encodings = {
            'WA': 'utf8', 'CO': 'latin1', 'GA': 'latin-1',
            'HI': 'Windows-1252', 'MAS': 'ascii', 'NCAL': 'utf-8', 
            'NW': 'Windows-1252', 'SCAL': 'utf-8'
        }
        
        # Use region-specific separator and encoding or provided default
        actual_separator = known_separators.get(region_code, separator)
        actual_encoding = known_encodings.get(region_code, encoding)
        
        # Ensure we never use None as separator
        if actual_separator is None:
            actual_separator = '|'
            print(f"Warning: No separator defined for region {region_code}, using default '|'")
            
        blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        
        container_client = blob_service_client.get_container_client(container_name)
        
        # Use fixed blob name pattern
        blob_name = f"{blob_prefix}{region_code}_batch.txt"
        print(f"Using blob: {blob_name}")
        
        # Get blob client
        blob_client = container_client.get_blob_client(blob_name)
        
        # Check if blob exists
        try:
            blob_properties = blob_client.get_blob_properties()
        except ResourceNotFoundError:
            print(f"Blob '{blob_name}' not found")
            if return_format.lower() == 'dataframe':
                return pd.DataFrame()
            return []
        
        # First, download just enough bytes to get the header
        # Most headers are within 10KB, but use a larger buffer to be safe
        header_bytes = 10 * 1024  
        header_stream = blob_client.download_blob(offset=0, length=header_bytes)
        header_text = header_stream.readall().decode(actual_encoding, errors='replace')
        
        # Extract just the header line (first line)
        header_line = header_text.splitlines()[0] if header_text else ""
        header = header_line.split(actual_separator)
        
        if not header:
            print("Failed to read header from blob")
            if return_format.lower() == 'dataframe':
                return pd.DataFrame()
            return []
            
        # Now calculate the offset for data rows based on skip
        # This is an approximation - we'll download a chunk that should contain what we need
        avg_line_bytes = len(header_line) + 10  # Rough estimate of bytes per line
        data_offset = header_bytes  # Start after the header chunk
        
        if skip > 0:
            # Skip beyond what we might have already downloaded in the header chunk
            remaining_skip = max(0, skip - (header_bytes // avg_line_bytes))
            data_offset = header_bytes + (remaining_skip * avg_line_bytes)
        
        # Download data chunk - use a buffer size based on limit and average line size
        # Add extra padding to ensure we get enough data
        data_length = min((limit + 100) * avg_line_bytes, blob_properties.size - data_offset)
        
        if data_offset >= blob_properties.size:
            print("Skip value exceeds file size")
            if return_format.lower() == 'dataframe':
                return pd.DataFrame(columns=header)
            return []
        
        # Download the data chunk
        data_stream = blob_client.download_blob(offset=data_offset, length=data_length)
        data_text = data_stream.readall().decode(actual_encoding, errors='replace')
        data_lines = data_text.splitlines()
        
        # Process lines into rows
        rows = []
        line_count = 0
        
        for line in data_lines:
            if not line.strip():
                continue
                
            # Only process if we have data (not header line again)
            if line != header_line:
                values = line.split(actual_separator)
                # Ensure values match header length
                while len(values) < len(header):
                    values.append("")
                if len(values) > len(header):
                    values = values[:len(header)]
                    
                row = dict(zip(header, values))
                
                # Apply query filtering if needed
                if query and not all(row.get(k) == str(v) for k, v in query.items()):
                    continue
                        
                if column_values and not all(row.get(k) in [str(v) for v in (val if isinstance(val, list) else [val])] 
                                          for k, val in column_values.items()):
                    continue
                
                # Filter fields if requested
                if fields:
                    row = {k: v for k, v in row.items() if k in fields}
                    
                rows.append(row)
                line_count += 1
                
                # Stop if we've reached the requested limit
                if limit > 0 and line_count >= limit:
                    break
        
        # Convert to DataFrame if needed
        if return_format.lower() == 'dataframe':
            df = pd.DataFrame(rows)
            print(f"Retrieved {len(df)} records from blob {blob_name}")
            track_memory_usage("Completed Azure blob data retrieval")
            return df
        
        print(f"Retrieved {len(rows)} records from blob {blob_name}")
        track_memory_usage("Completed Azure blob data retrieval")
        return rows
        
    except Exception as e:
        print(f"Error retrieving data from Azure Blob: {str(e)}")
        if return_format.lower() == 'dataframe':
            return pd.DataFrame()
        return []

async def query_sql_server(server, database, username, password, query, params=None):
    """
    Asynchronously connect to Microsoft SQL Server and execute a query
    """
    try:
        # Build connection string
        conn_str = (
            f"DRIVER={{ODBC Driver 17 for SQL Server}};"
            f"SERVER={server};"
            f"DATABASE={database};"
            f"UID={username};"
            f"PWD={password};"
            f"Connection Timeout=60;"
            f"LoginTimeout=60;"
        )
        
        # Run database operations in a thread pool to avoid blocking the event loop
        return await asyncio.to_thread(
            lambda: _execute_query(conn_str, query, params)
        )
        
    except Exception as e:
        print(f"Error: {str(e)}")
        raise

def _execute_query(conn_str, query, params=None):
    """Helper function to execute query in thread pool"""
    conn = None
    try:
        conn = pyodbc.connect(conn_str)
        if params:
            df = pd.read_sql(query, conn, params=params)
        else:
            df = pd.read_sql(query, conn)
        return df
    finally:
        if conn:
            conn.close()


async def query_sql_server_streaming(server, database, username, password, query, output_path, params=None):
    """
    Connect to Microsoft SQL Server and stream results directly to a CSV file
    
    Parameters:
    - server: SQL Server hostname or IP
    - database: Database name
    - username: SQL Server authentication username
    - password: SQL Server authentication password
    - query: SQL query to execute
    - output_path: Path to write CSV output
    - params: Optional parameters for parameterized queries
    
    Returns:
    - Path to the CSV file containing results
    """
    try:
        # Build connection string
        conn_str = (
            f"DRIVER={{ODBC Driver 17 for SQL Server}};"
            f"SERVER={server};"
            f"DATABASE={database};"
            f"UID={username};"
            f"PWD={password};"
            f"Connection Timeout=60;"  # Increase from default 15 seconds
            f"LoginTimeout=60;"        # Explicitly set login timeout
        )
        
        # Establish connection
        conn = pyodbc.connect(conn_str)
        print("Connection established successfully.")
        
        # Create cursor and execute query
        cursor = conn.cursor()
        if params:
            cursor.execute(query, params)
        else:
            cursor.execute(query)
            
        # Get column names
        columns = [column[0] for column in cursor.description]
        
        # Stream results directly to CSV file
        with open(output_path, 'w', newline='') as csvfile:
            writer = csv.writer(csvfile, delimiter='|')
            writer.writerow(columns)  # Write header
            
            # Fetch and write rows in batches to minimize memory usage
            batch_size = 50000
            while True:
                rows = cursor.fetchmany(batch_size)
                if not rows:
                    break
                    
                # Write batch to file
                writer.writerows(rows)
                
                # Force garbage collection
                gc.collect()
        
        return output_path
        
    except Exception as e:
        print(f"Error: {str(e)}")
        raise
        
    finally:
        # Ensure connection is closed
        if 'conn' in locals() and conn:
            conn.close()



async def region_data_sql_db(region: str, sql_table_name: str = None, provider_npi_column: str = None, sql_query: str = None) -> str:
    """
    Query data from SQL database and save it to a temporary CSV file
    
    Returns:
    - Path to CSV file containing query results
    """
    track_memory_usage(f"Starting SQL query for region {region}")
    
    # Normalize region code
    region = region.upper().replace('KP', '')
    
    # Get region-specific table name mapping
    table_region = {
        'WA': 'STAGE_WA_ALL', 'CO': 'STAGE_CO_ALL', 'GA': 'STAGE_GA_ALL',
        'HI': 'STAGE_HI_ALL', 'MAS': 'STAGE_MAS_ALL', 'NCAL': 'STAGE_NCAL_ALL',
        'NW': 'STAGE_NW_ALL', 'SCAL': 'STAGE_SCAL_ALL'
    }
    
    # Get provider NPI column mapping
    provider_npi_column_region = {
        'WA': '96-Pvd_NPI', 'CO': '96-Pvd_NPI', 'GA': 'NPI',
        'HI': 'provnpi', 'MAS': 'ProvNPI', 'NCAL': '96-Pvd_NPI', 
        'SCAL': '96-Pvd_NPI', 'NW': 'Provider NPI'
    }
    
    # Get MongoDB collection mapping
    collection_region = {
            'WA': 'WA_batch', 'CO': 'CO_batch', 'GA': 'GA_batch',
            'HI': 'HI_batch', 'MAS': 'MAS_batch', 'NCAL': 'NCAL_batch',
            'NW': 'NW_batch', 'SCAL': 'SCAL_batch'
        }
    
    known_separators = {
            'WA': '|', 'CO': '|', 'GA': ',', 'HI': '|',
            'MAS': '|', 'NCAL': '|', 'SCAL': '|'
        }
        
        
    known_encodings = {
            'WA': 'utf8', 'CO': 'latin1', 'GA': 'latin-1',
            'HI': 'Windows-1252', 'MAS': 'ascii', 'NCAL': 'utf-8', 
            'NW': 'Windows-1252', 'SCAL': 'utf-8'
        }
    
    sql_identifier_column_region = {
            'WA': 'IDENTIFIER', 'CO': 'IDENTIFIER', 'GA': '',
            'HI': 'IDENTIFIER', 'MAS': 'IDENTIFIER', 'NCAL': 'IDENTIFIER',
            'SCAL': 'IDENTIFIER', 'NW': 'IDENTIFIER'
        }

    sql_pvdnpi_column_region = {
            'WA': 'PVD_NPI', 'CO': 'PVD_NPI', 'GA': 'NPI',
            'HI': 'PROVNPI', 'MAS': 'PROVIDER_NPI', 'NCAL': 'PVD_NPI',
            'SCAL': 'PVD_NPI', 'NW': 'PROVIDER_NPI'
        }
    
    table_name = sql_table_name or table_region.get(region)
    npi_column = provider_npi_column or provider_npi_column_region.get(region)
    
    
    if not table_name:
        raise ValueError(f"No SQL table mapping found for region: {region}")
    
    if not npi_column:
        raise ValueError(f"No provider NPI column mapping found for region: {region}")
    
    # Create temporary file for CSV output
    
    # Build SQL query
    db_server = global_config.EPDM_SERVER
    db_database = global_config.EPDM_DATABASE
    db_username = global_config.EPDM_USERNAME
    db_password = global_config.EPDM_PASSWORD

    sql_npi_column = sql_pvdnpi_column_region.get(region)
    sql_identifier = sql_identifier_column_region.get(region, 'IDENTIFIER')

    if sql_query is None and region != 'WA':
        sql_query = f"SELECT * FROM {database}.epdm.{table_name} ORDER BY {sql_npi_column} \
        OFFSET 0 ROWS FETCH NEXT 50000 ROWS ONLY"

    elif sql_query is None and region == 'WA':
        sql_query = f"SELECT * FROM {database}.epdm.{table_name} WHERE {sql_identifier}= 'I' ORDER BY {sql_npi_column} \
            OFFSET 0 ROWS FETCH NEXT 50000 ROWS ONLY"
    else: 
        sql_query = sql_query
    
    # Execute SQL query and stream directly to CSV
    track_memory_usage("Before SQL query execution")

    # csv_path = query_sql_server_streaming(
    #     server=db_server,
    #     database=db_database,
    #     username=db_username,
    #     password=db_password,
    #     query=sql_query,
    #     output_path=temp_csv_path
    # )

    sql_df = await query_sql_server(
        server=db_server,
        database=db_database,
        username=db_username,
        password=db_password,
        query=sql_query
    )

    column_db_df = get_region_data_blob(
            region_code=region, 
            limit = 3
         )
    # Extract just the column names
    blob_db_columns = column_db_df.columns.tolist() if not column_db_df.empty else []


    #print ('********************', sql_df['UPDATE_TS'][0:10])

    track_memory_usage("After SQL query execution")

    # If SQL data was retrieved successfully, reshape it
    if sql_df is not None and not sql_df.empty:
        sql_df = sql_df[sql_df.columns[0:len(blob_db_columns)+1]] 
        sql_df.rename(columns={sql_df.columns[0]: 'STAGE_Index'}, inplace=True)
        sql_df.columns =  [sql_df.columns[0]] + blob_db_columns
        return sql_df
    else:
        # If SQL failed, return the MongoDB data directly
        return "FAILED"


def append_batch_to_azure_blob(
    batch_data: Union[pd.DataFrame, str, bytes],
    connection_string: str,
    container_name: str, 
    blob_name: str,
    create_if_not_exists: bool = True,
    separator: str = '|',
    encoding: str = 'utf-8',
    content_type: str = 'text/plain',
    include_header: Optional[bool] = None,
    log_progress: bool = True
) -> bool:
    """
    Append a batch of data to an Azure Blob Storage append blob.
    """
    logger = logging.getLogger(__name__)
    
    try:
        # Create a BlobServiceClient
        blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        
        # Get a reference to the container
        container_client = blob_service_client.get_container_client(container_name)
        
        # Check if the container exists, create if not
        try:
            container_client.get_container_properties()
        except ResourceNotFoundError:
            if log_progress:
                logger.info(f"Creating container: {container_name}")
            container_client.create_container()
        
        # Get a blob client for the append blob
        blob_client = container_client.get_blob_client(blob_name)
        
        # Check if the blob exists, create if not
        blob_exists = True
        try:
            blob_client.get_blob_properties()
        except ResourceNotFoundError:
            blob_exists = False
        
        if not blob_exists:
            if create_if_not_exists:
                if log_progress:
                    logger.info(f"Creating append blob: {blob_name}")
                
                # Create with proper content settings
                content_settings = ContentSettings(content_type=content_type)
                # Use the standard blob client to create an append blob
                blob_client.create_append_blob(content_settings=content_settings)
            else:
                raise ValueError(f"Blob {blob_name} does not exist and create_if_not_exists is False")
        
        # Determine whether to include header based on parameters and blob existence
        use_header = False
        if isinstance(batch_data, pd.DataFrame):
            if include_header is None:
                # Include header only for the first batch when creating a new blob
                use_header = not blob_exists
            else:
                # Explicitly follow the include_header parameter
                use_header = include_header
        
        # Convert batch data to bytes format
        if isinstance(batch_data, pd.DataFrame):
            # Convert DataFrame to CSV string
            batch_content = io.StringIO()
            batch_data = batch_data.reset_index(drop=True)  # Add this line
            batch_data.to_csv(batch_content, sep=separator, index=False, header=use_header)
            content_to_append = batch_content.getvalue().encode(encoding)
        elif isinstance(batch_data, str):
            # If it's already a string, just encode it
            content_to_append = batch_data.encode(encoding)
        elif isinstance(batch_data, bytes):
            # If it's already bytes, use directly
            content_to_append = batch_data
        else:
            # Try to convert to string if it's some other type
            content_to_append = str(batch_data).encode(encoding)
        
        # Append the batch data to the blob using the standard blob client
        blob_client.append_block(content_to_append)
        
        if log_progress:
            # Convert bytes to KB for logging
            size_kb = len(content_to_append) / 1024
            logger.info(f"Appended {size_kb:.2f} KB to {blob_name}")
        
        return True
    
    except Exception as e:
        error_msg = f"Error appending to blob {blob_name}: {str(e)}"
        logger.error(error_msg)
        return False

async def region_data_from_file(
    file_path: str,
    provider_npi_column: str,
    provider_npis: Union[List[str], set[str]] = None,
    num_rows_to_get: Optional[int] = None,
    region: str = "CO",
    separator: str = None,
    encoding: str = None,
    batch_size: int = 20000,
    notify_job_update_func = None,
    job_id: str = None,
    identifier_column_region: Optional[str] = None
) -> pd.DataFrame:
    """
    Process a file directly from Azure Blob Storage,
    filtering rows that match specific provider NPIs or retrieving a specific number of rows.
    
    Args:
        file_path: Azure Blob path (must start with "HPPDM_TESTDATA/")
        provider_npi_column: Column name containing provider NPIs
        provider_npis: List/Set of NPIs to filter by
        num_rows_to_get: Number of rows to retrieve (if not filtering by NPIs)
        region: Region code to determine settings if not explicitly provided
        separator: Column delimiter in file (if None, will be determined by region)
        encoding: File encoding (if None, will be determined by region)
        batch_size: Processing batch size for memory efficiency
        notify_job_update_func: Optional async function for job status updates
        job_id: Optional job ID for status updates
        identifier_column_region: Optional column name to filter by identifier='I' when retrieving rows
        
    Returns:
        DataFrame containing only rows with matching provider NPIs or requested number of rows
    """
    track_memory_usage("Starting region_data_from_file function")
    
    # Determine if file_path is a blob path
    is_blob_path = file_path and isinstance(file_path, str) and file_path.startswith("HPPDM_TESTDATA/")
    
    if not is_blob_path:
        error_message = f"Error: File path '{file_path}' is not a valid blob path. Expected path starting with 'HPPDM_TESTDATA/'."
        print(error_message)
        
        if notify_job_update_func and job_id:
            await notify_job_update_func(
                job_id,
                JobStatus.FAILED,
                error_message
            )
            await asyncio.sleep(0)
        
        raise ValueError(error_message)
    
    # Determine if we're filtering by NPI list or just getting a row count
    filtering_by_npis = provider_npis is not None
    
    # If filtering by NPIs, convert to set for faster lookups
    if filtering_by_npis:
        # Convert to set of strings for consistent comparison
        target_npis = {str(npi).strip() for npi in provider_npis}
    
    # Get region-specific settings if not explicitly provided
    if not separator:
        known_separators = {
            'WA': '|', 'CO': '|', 'GA': ',', 'HI': '|',
            'MAS': '|', 'NCAL': '|', 'SCAL': '|'
        }
        separator = known_separators.get(region, '|')
    
    if not encoding:
        known_encodings = {
            'WA': 'utf8', 'CO': 'latin1', 'GA': 'latin-1',
            'HI': 'Windows-1252', 'MAS': 'ascii', 'NCAL': 'utf-8', 
            'NW': 'Windows-1252', 'SCAL': 'utf-8'
        }
        encoding = known_encodings.get(region, 'utf-8')
    
    # Get identifier column name for this region if not explicitly provided
    if identifier_column_region is None:
        default_identifier_columns = {
            'WA': '0-Identifier', 'CO': '0-Identifier', 'GA': 'Provider ID',
            'HI': 'Identifier', 'MAS': 'Identifier', 'NCAL': '0-Identifier',
            'SCAL': '0-Identifier', 'NW': 'Identifier'
        }
        identifier_column_region = default_identifier_columns.get(region, '0-Identifier')
    
    # Initialize storage for matched rows
    matched_chunks = []
    total_rows = 0
    matched_rows = 0
    processed_chunks = 0
    
    if notify_job_update_func and job_id:
        if filtering_by_npis:
            await notify_job_update_func(
                job_id,
                JobStatus.PROCESSING,
                f"Searching for {len(target_npis)} specific provider NPIs in blob {file_path}"
            )
            await asyncio.sleep(0)
        elif num_rows_to_get is not None:
            if identifier_column_region:
                await notify_job_update_func(
                    job_id,
                    JobStatus.PROCESSING,
                    f"Extracting {num_rows_to_get} rows with Identifier='I' from blob {file_path}"
                )
                await asyncio.sleep(0)
            else:
                await notify_job_update_func(
                    job_id,
                    JobStatus.PROCESSING,
                    f"Extracting {num_rows_to_get} rows from blob {file_path}"
                )
                await asyncio.sleep(0)
        else:
            await notify_job_update_func(
                job_id,
                JobStatus.PROCESSING,
                f"Extracting all rows from blob {file_path}"
            )
            await asyncio.sleep(0)
    
    try:
        # Create blob service client to access Azure Blob Storage
        blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        container_client = blob_service_client.get_container_client("hptsapis")
        
        # Get blob client for the file
        blob_client = container_client.get_blob_client(file_path)
        
        # Check if blob exists
        try:
            blob_properties = blob_client.get_blob_properties()
        except ResourceNotFoundError:
            error_message = f"Blob {file_path} not found in container 'hptsapis'"
            print(error_message)
            if notify_job_update_func and job_id:
                await notify_job_update_func(
                    job_id,
                    JobStatus.FAILED,
                    error_message
                )
                await asyncio.sleep(0)
            raise ValueError(error_message)
        
        # Download the blob data - we'll process it in memory
        if notify_job_update_func and job_id:
            await notify_job_update_func(
                job_id,
                JobStatus.PROCESSING,
                f"Downloading data from blob {file_path}"
            )
            await asyncio.sleep(0)

        # Download blob content into memory
        download_stream = blob_client.download_blob()
        
        # Use StringIO to create a file-like object from the downloaded content
        content = io.StringIO(download_stream.readall().decode(encoding, errors='replace'))
        
        # Process the data in chunks using pandas
        if notify_job_update_func and job_id:
            await notify_job_update_func(
                job_id,
                JobStatus.PROCESSING,
                f"Processing data from blob {file_path}"
            )
            await asyncio.sleep(0)
        
        # Read the data in chunks from the StringIO object
        for chunk in pd.read_csv(
            content,
            sep=separator,
            chunksize=batch_size,
            dtype=str,
            low_memory=False,
            on_bad_lines='skip'
        ):
            processed_chunks += 1
            chunk_rows = len(chunk)
            total_rows += chunk_rows
            
            # Clean column names
            chunk.columns = chunk.columns.str.strip()
            
            # Check if the specified NPI column exists in this chunk
            if provider_npi_column not in chunk.columns:
                if notify_job_update_func and job_id:
                    await notify_job_update_func(
                        job_id,
                        JobStatus.PROCESSING,
                        f"Error: Specified provider NPI column '{provider_npi_column}' not found in chunk {processed_chunks}"
                    )
                    await asyncio.sleep(0)
                continue
            
            # Clean the NPI column to ensure proper matching
            chunk[provider_npi_column] = chunk[provider_npi_column].astype(str).str.strip()
            
            # Apply filtering based on the request type
            if filtering_by_npis:
                # Filter by specific NPIs
                matching_rows = chunk[chunk[provider_npi_column].isin(target_npis)]
                
                if not matching_rows.empty:
                    matched_chunks.append(matching_rows)
                    matched_rows += len(matching_rows)
                    found_npis = set(matching_rows[provider_npi_column])
                    
                    if notify_job_update_func and job_id and (processed_chunks % 5 == 0):
                        await notify_job_update_func(
                            job_id,
                            JobStatus.PROCESSING,
                            f"Found {len(found_npis)} unique NPIs ({matched_rows} total rows) in {processed_chunks} chunks"
                        )
                        await asyncio.sleep(0)
            else:
                # Just getting a specific number of rows
                if num_rows_to_get is not None and identifier_column_region and identifier_column_region in chunk.columns:
                    # Filter by identifier column = 'I'
                    filtered_chunk = chunk[chunk[identifier_column_region] == 'I']
                    
                    if not filtered_chunk.empty:
                        matched_chunks.append(filtered_chunk)
                        matched_rows += len(filtered_chunk)
                        
                        if notify_job_update_func and job_id and (processed_chunks % 5 == 0):
                            await notify_job_update_func(
                                job_id,
                                JobStatus.PROCESSING,
                                f"Found {matched_rows} rows with Identifier='I' in {processed_chunks} chunks"
                            )
                            await asyncio.sleep(0)
                else:
                    # Get all rows or identifier column not found
                    matched_chunks.append(chunk)
                    matched_rows += chunk_rows
                    
                    if num_rows_to_get is not None and identifier_column_region and identifier_column_region not in chunk.columns:
                        if notify_job_update_func and job_id and (processed_chunks % 5 == 0):
                            await notify_job_update_func(
                                job_id,
                                JobStatus.PROCESSING,
                                f"Warning: Identifier column '{identifier_column_region}' not found - using unfiltered data"
                            )
                            await asyncio.sleep(0)
                
                # If we have enough rows, stop processing
                if num_rows_to_get is not None and matched_rows >= num_rows_to_get:
                    if notify_job_update_func and job_id:
                        await notify_job_update_func(
                            job_id,
                            JobStatus.PROCESSING,
                            f"Collected requested {num_rows_to_get} rows in {processed_chunks} chunks"
                        )
                        await asyncio.sleep(0)
                    break
            
            # Force garbage collection after processing each chunk
            if processed_chunks % 10 == 0:
                gc.collect()
        
        # Close the StringIO object to free memory
        content.close()
        
        # Combine all matched chunks
        if matched_chunks:
            result_df = pd.concat(matched_chunks, ignore_index=True)
            
            # If we were getting a specific number of rows, truncate to that number
            if not filtering_by_npis and num_rows_to_get is not None and len(result_df) > num_rows_to_get:
                result_df = result_df.iloc[:num_rows_to_get]
            
            if notify_job_update_func and job_id:
                if filtering_by_npis:
                    found_npis = set(result_df[provider_npi_column])
                    missing_npis = target_npis - found_npis
                    message = f"Found {len(found_npis)} of {len(target_npis)} requested NPIs ({len(result_df)} rows)"
                    if missing_npis and len(missing_npis) < 10:
                        message += f". Missing NPIs: {', '.join(list(missing_npis)[:10])}"
                elif identifier_column_region and num_rows_to_get is not None:
                    message = f"Retrieved {len(result_df)} rows with Identifier='I' as requested"
                else:
                    message = f"Retrieved {len(result_df)} rows as requested"

                await notify_job_update_func(
                    job_id,
                    JobStatus.PROCESSING,
                    message
                )
                await asyncio.sleep(0)
                
            track_memory_usage("Completed region_data_from_file function", force_gc=True)
            return result_df
        else:
            if notify_job_update_func and job_id:
                if filtering_by_npis:
                    message = f"No matches found for the {len(target_npis)} requested NPIs in {total_rows} processed rows"
                elif identifier_column_region and num_rows_to_get is not None:
                    message = f"No rows found with Identifier='I' in the file"
                else:
                    message = "No rows found in the file"

                await notify_job_update_func(
                    job_id,
                    JobStatus.PROCESSING,
                    message
                )
                await asyncio.sleep(0)
            
            # Return an empty DataFrame
            return pd.DataFrame()
            
    except Exception as e:
        if notify_job_update_func and job_id:
            await notify_job_update_func(
                job_id,
                JobStatus.PROCESSING,
                f"Error processing blob: {str(e)}"
            )
            await asyncio.sleep(0)
        track_memory_usage("Error in region_data_from_file function")
        raise
async def append_new_records_from_blob(
    connection_string: str,
    container_name: str,
    blob_name: str,
    temp_blob_path: str,
    df_result_all: pd.DataFrame,
    provider_npi_column: str,
    separator: str = '|',
    encoding: str = 'utf-8',
    batch_size: int = 20000,
    include_header: bool = False,
    log_progress: bool = True,
    notify_job_update_func=None,
    job_id: str = None
) -> Dict[str, Any]:
    """
    Reads data from a temp Azure blob file, finds records not in df_result_all (by provider_npi_column),
    and appends them to the output blob.
    """
    logger = logging.getLogger(__name__)

    track_memory_usage("Starting append_new_records_from_blob function")

    try:
        # Get set of existing NPIs for fast lookup
        existing_npis = set(df_result_all[provider_npi_column].astype(str).str.strip())

        # Prepare Azure Blob client
        blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        container_client = blob_service_client.get_container_client(container_name)
        temp_blob_client = container_client.get_blob_client(temp_blob_path)

        # Download temp blob content
        download_stream = temp_blob_client.download_blob()
        content = io.StringIO(download_stream.readall().decode(encoding, errors='replace'))

        # Read in batches
        new_records = []
        total_appended = 0
        is_first_batch = not append_batch_to_azure_blob  # Only True if blob does not exist

        for chunk in pd.read_csv(content, sep=separator, chunksize=batch_size, dtype=str, low_memory=False, on_bad_lines='skip'):
            chunk[provider_npi_column] = chunk[provider_npi_column].astype(str).str.strip()
            # Filter for records not in df_result_all
            mask = ~chunk[provider_npi_column].isin(existing_npis)
            new_chunk = chunk[mask]
            if not new_chunk.empty:
                # Append to output blob
                result = append_batch_to_azure_blob(
                    batch_data=new_chunk,
                    connection_string=connection_string,
                    container_name=container_name,
                    blob_name=blob_name,
                    create_if_not_exists=is_first_batch,
                    separator=separator,
                    encoding=encoding,
                    include_header=include_header if is_first_batch else False,
                    log_progress=log_progress
                )
                if not result:
                    raise Exception("Failed to append new records to blob")
                total_appended += len(new_chunk)
                is_first_batch = False  # Only include header for the first batch

            # Optionally update job status
            if notify_job_update_func and job_id:
                await notify_job_update_func(
                    job_id,
                    JobStatus.PROCESSING,
                    f"Appended {total_appended} new records from temp blob"
                )
                await asyncio.sleep(0)

            # Free memory
            del new_chunk
            gc.collect()

        track_memory_usage("Completed append_new_records_from_blob function", force_gc=True)
        return {
            "success": True,
            "total_appended": total_appended,
            "blob_name": blob_name
        }

    except Exception as e:
        logger.error(f"Error in append_new_records_from_blob: {str(e)}")
        if notify_job_update_func and job_id:
            try:
                await notify_job_update_func(
                    job_id,
                    JobStatus.FAILED,
                    f"Error appending new records from blob: {str(e)}"
                )
                await asyncio.sleep(0)
            except:
                pass
        return {
            "success": False,
            "error": str(e)
        }

async def query_region_and_append_to_azure_blob(
    connection_string: str,
    container_name: str,
    blob_name: str,
    region: str,
    sql_query: str = None,
    batch_size: int = 20000,  # Changed batch size to 20000
    separator: str = '|',
    encoding: str = 'utf-8',
    include_header: bool = False,
    log_progress: bool = True,
    notify_job_update_func = None,
    job_id: str = None,
) -> Dict[str, Any]:
    """
    Query data using region_data_sql_db and append the results to an Azure Blob Storage blob.
    Processes data in batches to minimize memory usage.
    
    Args:
        connection_string: Azure Blob Storage connection string
        container_name: Container name for the blob
        blob_name: Name of the blob to append data to
        region: Region code (CO, WA, etc.)
        sql_query: Custom SQL query to execute (optional)
        batch_size: Number of rows to process in each batch
        separator: Column separator for CSV format (used for DataFrames)
        encoding: Text encoding to use
        include_header: Whether to include header row in first batch
        log_progress: Whether to log progress
        notify_job_update_func: Optional async function for job status updates
        job_id: Optional job ID for status updates
        
    Returns:
        Dict with metadata about the operation
    """
    logger = logging.getLogger(__name__)
    
    # Track metrics
    start_time = time.time()
    total_rows = 0
    total_batches = 0

    track_memory_usage("Starting query_region_and_append_to_azure_blob function")
    
    conn = None
    cursor = None
    
    try:
        # Normalize region code
        region = region.upper().replace('KP', '')
        
        # Get mapping for provider NPI column based on region
        provider_npi_column_region = {
            'WA': '96-Pvd_NPI', 'CO': '96-Pvd_NPI', 'GA': 'NPI',
            'HI': 'provnpi', 'MAS': 'ProvNPI', 'NCAL': '96-Pvd_NPI', 
            'SCAL': '96-Pvd_NPI', 'NW': 'Provider NPI'
        }
        
        # Get database tables and setup
        table_region = {
            'WA': 'STAGE_WA_ALL', 'CO': 'STAGE_CO_ALL', 'GA': 'STAGE_GA_ALL',
            'HI': 'STAGE_HI_ALL', 'MAS': 'STAGE_MAS_ALL', 'NCAL': 'STAGE_NCAL_ALL',
            'NW': 'STAGE_NW_ALL', 'SCAL': 'STAGE_SCAL_ALL'
        }

        sql_identifier_column_region = {
            'WA': 'IDENTIFIER', 'CO': 'IDENTIFIER', 'GA': '',
            'HI': 'IDENTIFIER', 'MAS': 'IDENTIFIER', 'NCAL': 'IDENTIFIER',
            'SCAL': 'IDENTIFIER', 'NW': 'IDENTIFIER'
        }

        sql_pvdnpi_column_region = {
            'WA': 'PVD_NPI', 'CO': 'PVD_NPI', 'GA': 'NPI',
            'HI': 'PROVNPI', 'MAS': 'PROVIDER_NPI', 'NCAL': 'PVD_NPI',
            'SCAL': 'PVD_NPI', 'NW': 'PROVIDER_NPI'
        }
        
        provider_npi_column = provider_npi_column_region.get(region)
        
        if log_progress:
            logger.info(f"Starting query for region {region}")
        
        if notify_job_update_func and job_id:
            await notify_job_update_func(
                job_id, 
                JobStatus.PROCESSING, 
                f"Starting data query for region {region}"
            )
            await asyncio.sleep(0)
        
        # SQL Connection setup
        db_server = global_config.EPDM_SERVER
        db_database = global_config.EPDM_DATABASE
        db_username = global_config.EPDM_USERNAME
        db_password = global_config.EPDM_PASSWORD
        
        # Generate the SQL query if not provided
        stage_index = f"STAGE_{region}_ALL_IK"
        pvd_npi_sql = sql_pvdnpi_column_region.get(region, 'PVD_NPI')
        identifier_sql = sql_identifier_column_region.get(region, 'IDENTIFIER')

        if sql_query is None:
            table_name = table_region.get(region)
            if not table_name:
                raise ValueError(f"No SQL table mapping found for region: {region}")
                
            if region != 'WA':
                
                sql_query = f"SELECT * FROM {db_database}.epdm.{table_name} ORDER BY {stage_index}"
            else:
                sql_query = f"SELECT * FROM {db_database}.epdm.{table_name} WHERE {identifier_sql}= 'I' ORDER BY {pvd_npi_sql}"
        
        # Build connection string and connect
        conn_str = (
            f"DRIVER={{ODBC Driver 17 for SQL Server}};"
            f"SERVER={db_server};"
            f"DATABASE={db_database};"
            f"UID={db_username};"
            f"PWD={db_password};"
            f"TrustServerCertificate=yes"  # Added for TLS connections
        )
        
        conn = pyodbc.connect(conn_str)
        print("Connection established successfully.")
        
        # Create cursor and execute query with row-by-row fetching
        cursor = conn.cursor()

        # First get total count
        # count_query = f"SELECT COUNT(*) FROM ({sql_query}) as count_query"
        # cursor.execute(count_query)

        # total_rows = cursor.fetchone()[0]
        # print(f"********************************************************Total rows to be processed: {total_rows}")
        
        cursor.close()
        cursor = conn.cursor()
        #cursor.execute(sql_query)
        await asyncio.to_thread(cursor.execute, sql_query)

        
        # Get column names for header
        columns = [column[0] for column in cursor.description]
        
        # Initialize Azure blob
        is_first_batch = True

        column_db_df = get_region_data_blob(
                         region_code=region, 
                         limit=3)
        
        # Process in batches
        while True:
            # Fetch one batch - track memory before and after
            track_memory_usage(f"Before fetching batch {total_batches + 1}")
            rows = await asyncio.to_thread(cursor.fetchmany, batch_size)

            # print('*************************************************',rows[0:2])

            if not rows:
                break
                
            batch_size_actual = len(rows)
            total_rows += batch_size_actual
            total_batches += 1
            
            # Convert to list of dictionaries first instead of directly to DataFrame
            # This can help avoid some memory overhead in pandas
            list_of_dicts = []
            
        # # Extract just the column names
            blob_db_columns = column_db_df.columns.tolist() if not column_db_df.empty else []

            # Then modify the row processing to only include blob columns
            for row in rows:
                # Only create dictionary entries for columns that exist in the trigger file
                row_dict = {}
                for i in range(0,len(blob_db_columns)):
                    if i!=0:
                        col_name = columns[i]
                    else:
                        col_name = 'STAGE_Index'    
                    row_dict[col_name] = row[i]
                list_of_dicts.append(row_dict)
                        
            # Clear rows variable to free memory
            rows = None
            
            # Create DataFrame for this batch only
            batch_df = pd.DataFrame(list_of_dicts)
            batch_df = batch_df.reset_index(drop=True)  # Add this line
            batch_df = batch_df.drop(batch_df.columns[0], axis=1)
            # Clear list_of_dicts to free memory
            list_of_dicts = None
            
            track_memory_usage(f"After converting batch {total_batches} to DataFrame")
            
            # Append batch to blob
            batch_include_header = include_header if is_first_batch else False
            
            # Stream the DataFrame directly to a StringIO object and then to bytes
            batch_content = io.StringIO()
            batch_df.to_csv(batch_content, sep=separator, index=False, header=batch_include_header)
            batch_bytes = batch_content.getvalue().encode(encoding)
            
            # Clear DataFrame to free memory
            del batch_df
            batch_df = None
            batch_content.close()
            
            # Append bytes directly
            result = append_batch_to_azure_blob(
                batch_data= batch_bytes,
                connection_string=connection_string,
                container_name=container_name,
                blob_name=blob_name,
                create_if_not_exists=is_first_batch,
                separator=separator,
                encoding=encoding,
                include_header=batch_include_header,
                log_progress=True
            )
            
            # Clear batch_bytes to free memory
            batch_bytes = None
            
            if not result:
                raise Exception(f"Failed to append batch {total_batches} to blob")
            
            if log_progress:
                logger.info(f"Appended batch {total_batches} ({batch_size_actual} rows)")
            
            # Send status update every few batches
            if notify_job_update_func and job_id and total_batches % 5 == 0:
                await notify_job_update_func(
                    job_id, 
                    JobStatus.PROCESSING, 
                    f"Processed {total_rows} rows ({total_batches} batches)"
                )
                await asyncio.sleep(0)
            
            # Force garbage collection between batches
            gc.collect()
            track_memory_usage(f"After processing batch {total_batches}", force_gc=True)
            
            # No longer first batch
            is_first_batch = False
        
        # Calculate metrics
        elapsed_time = time.time() - start_time
        rows_per_second = total_rows / elapsed_time if elapsed_time > 0 else 0
        
        if log_progress:
            logger.info(f"Query and append completed: {total_rows} rows in {elapsed_time:.2f} seconds "
                       f"({rows_per_second:.2f} rows/sec)")
        
        if notify_job_update_func and job_id:
            await notify_job_update_func(
                job_id, 
                JobStatus.COMPLETED, 
                f"Successfully appended {total_rows} rows from region {region} to blob"
            )
            await asyncio.sleep(0)
        
        # Return metadata about the operation
        return {
            "success": True,
            "total_rows": total_rows,
            "total_batches": total_batches,
            "elapsed_seconds": elapsed_time,
            "rows_per_second": rows_per_second,
            "blob_name": blob_name,
            "region": region
        }
        
    except Exception as e:
        error_msg = f"Error in query_region_and_append_to_azure_blob: {str(e)}"
        logger.error(error_msg)
        
        if notify_job_update_func and job_id:
            try:
                await notify_job_update_func(
                    job_id, 
                    JobStatus.FAILED, 
                    f"Error appending region data: {str(e)}"
                )
                await asyncio.sleep(0)
            except:
                pass
        
        return {
            "success": False,
            "error": str(e),
            "total_rows": total_rows,
            "total_batches": total_batches,
            "region": region
        }
    finally:
        # Ensure resources are cleaned up
        if cursor:
            cursor.close()
            cursor = None
        
        if conn:
            conn.close()
            conn = None
            
        # Final garbage collection
        gc.collect()
        track_memory_usage("End of query_region_and_append_to_azure_blob function", force_gc=True)





def generate_and_save_file_to_azure_blob(
    data: Union[pd.DataFrame, str, bytes],
    region: str,
    file_name_prefix: str = 'generated_data',
    connection_string: str = global_config.AZURE_BLOB_STRING,
    container_name: str = "hptsapis",
    separator: str = '|',
    encoding: str = 'utf-8',
    batch_size: int = 20000,  # Changed batch size to 20000
    metadata: Optional[Dict[str, Any]] = None,
    append_mode: bool = False
) -> Dict[str, Any]:
    """
    Generates a file from DataFrame and saves it to Azure Blob Storage,
    with option to append to an existing file.
    
    Args:
        data: DataFrame, string or bytes to save
        region: Region code used in the blob name
        file_name_prefix: Prefix for the generated file name
        connection_string: Azure Blob Storage connection string
        container_name: Container name
        separator: Separator for CSV format (used for DataFrames)
        encoding: Text encoding to use
        batch_size: Number of rows to process in each batch
        metadata: Optional additional metadata
        append_mode: If True, append to existing file if it exists
        
    Returns:
        Dict with metadata about the operation
    """
    track_memory_usage("Starting Azure Blob file generation")
    
    # Generate a unique identifier
    unique_id = str(uuid.uuid4())
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    
    # Set up blob name using region
    blob_name = f"HPPDM_TESTDATA/TESTDATA/{region}_{file_name_prefix}_{timestamp}_{unique_id[:8]}.txt"
    
    # Create a BlobServiceClient
    blob_service_client = BlobServiceClient.from_connection_string(connection_string)
    
    # Get container client
    container_client = blob_service_client.get_container_client(container_name)
    
    # Check if container exists, create if not
    try:
        container_client.get_container_properties()
    except ResourceNotFoundError:
        print(f"Creating container: hptsapis")
        container_client.create_container()
    
    # Get blob client
    blob_client = blob_service_client.get_blob_client(
        container=container_name, 
        blob=blob_name
    )
    
    # Check if blob exists for append mode
    blob_exists = False
    if append_mode:
        try:
            blob_client.get_blob_properties()
            blob_exists = True
        except ResourceNotFoundError:
            blob_exists = False
    
    # Process data
    if isinstance(data, pd.DataFrame):
        total_rows = len(data)
        batch_count = (total_rows + batch_size - 1) // batch_size  # Ceiling division
        
        print(f"Writing {total_rows} rows to {blob_name} in {batch_count} batches")
        
        success = True
        row_count = 0
        
        for i in range(0, total_rows, batch_size):
            # Get the current batch
            batch_df = data.iloc[i:min(i+batch_size, total_rows)]
            batch_df = batch_df.reset_index(drop=True)  # Add this line
            row_count += len(batch_df)
            
            # First batch should be created with header, subsequent batches without header
            is_first_batch = (i == 0) and not (append_mode and blob_exists)
            
            # Use the append_batch_to_azure_blob function
            result = append_batch_to_azure_blob(
                batch_data= batch_df, #.drop(batch_df.columns[0], axis=1),
                connection_string=connection_string,
                container_name=container_name,
                blob_name=blob_name,
                create_if_not_exists=is_first_batch,
                separator=separator,
                encoding=encoding,
                include_header=is_first_batch,
                log_progress=True
            )
            
            if not result:
                print(f"Failed to write batch {i//batch_size + 1} of {batch_count}")
                success = False
                break
            
            print(f"Successfully wrote batch {i//batch_size + 1} of {batch_count} ({len(batch_df)} rows)")
            gc.collect()  # Force garbage collection after each batch
    
    elif isinstance(data, (str, bytes)):
        # Handle string or bytes content
        is_first_batch = not (append_mode and blob_exists)
        result = append_batch_to_azure_blob(
            batch_data=data,
            connection_string=connection_string,
            container_name=container_name,
            blob_name=blob_name,
            create_if_not_exists=is_first_batch,
            separator=separator,
            encoding=encoding,
            log_progress=True
        )
        success = result
        row_count = 1 if success else 0  # Placeholder for non-DataFrame data
    
    # Prepare metadata
    file_metadata = {
        "file_id": unique_id,
        "file_name": blob_name,
        "blob_url": f"https://{container_name}.blob.core.windows.net/{blob_name}",
        "container": container_name,
        "created_at": datetime.now().isoformat(),
        "separator": separator,
        "encoding": encoding,
        "success": success,
        "region": region
    }
    
    if isinstance(data, pd.DataFrame):
        file_metadata["row_count"] = row_count
    
    # Add additional metadata if provided
    if metadata:
        file_metadata.update(metadata)
    
    track_memory_usage("Completed Azure Blob file generation", force_gc=True)
    
    return file_metadata



class SharePointDownloader:
    def __init__(self, tenant_id, client_id, thumbprint, private_key, certificate, site_url):

        # self.tenant_id = global_config.SHAREPOINT_TENANTID
        # self.client_id = global_config.SHAREPOINT_CLIENTID
        # self.thumbprint = global_config.SHAREPOINT_THUMBPRINT
        # self.private_key =  global_config.SHAREPOINT_KEY
        # self.certificate = global_config.SHAREPOINT_CERT
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.thumbprint = thumbprint
        self.private_key = private_key
        self.certificate = certificate
        self.site_url = site_url
        self.access_token = None
        self.scope_url = "https://sp-cloud.kp.org"

    @staticmethod
    def sharepoint_link_to_relative_path(link):
        """
        Converts a SharePoint sharing link to a server-relative file path.
        """
        match = re.search(r"/r(/.+?)(?:\?|$)", link)
        if not match:
            raise ValueError("Could not extract relative path from link")
        return match.group(1)

    @staticmethod
    def is_token_expired(token):
        try:
            decoded_token = jwt.decode(token, options={"verify_signature": False})
            if not decoded_token or 'exp' not in decoded_token:
                raise ValueError('Invalid token')
            current_time = int(datetime.now().timestamp())
            return decoded_token['exp'] < current_time
        except Exception:
            return True

    def create_msal_client(self):
        authority = f"https://login.microsoftonline.com/{self.tenant_id}"
        return msal.ConfidentialClientApplication(
            client_id=self.client_id,
            authority=authority,
            client_credential={
                "thumbprint": self.thumbprint,
                "private_key": self.private_key,
                "certificate": self.certificate
            }
        )

    def get_access_token(self):
        msal_client = self.create_msal_client()
        token_response = msal_client.acquire_token_for_client(scopes=[f'{self.scope_url}/.default'])
        if 'access_token' in token_response:
            return token_response['access_token']
        else:
            raise RuntimeError(f"Error in token response: {token_response.get('error_description', token_response)}")

    def validate_and_acquire_token(self):
        if not all([self.client_id, self.tenant_id, self.certificate, self.private_key, self.thumbprint]):
            
            raise ValueError("One or more required environment variables are missing.")
        if self.access_token is None or self.is_token_expired(self.access_token):
            self.access_token = self.get_access_token()
        return self.access_token

    def download_file(self, sharepoint_link, local_filename=None):
        access_token = self.validate_and_acquire_token()
        file_relative_path = self.sharepoint_link_to_relative_path(sharepoint_link)
        if not local_filename:
            local_filename = file_relative_path.split('/')[-1]
        headers = {"Authorization": f"Bearer {access_token}"}
        endpoint = f"{self.site_url}/_api/web/GetFileByServerRelativeUrl('{file_relative_path}')/$value"
        response = requests.get(endpoint, headers=headers)
        if response.status_code == 200:
            with open(local_filename, 'wb') as f:
                f.write(response.content)
            print(f"File downloaded successfully to {local_filename}")
            return True
        else:
            print(f"Failed to download file. Status code: {response.status_code}")
            print(response.text)
            return False


    async def download_file_from_sharepoint(self, sharepoint_link, blob_name):
        """
        Asynchronously download a file from SharePoint and upload to Azure Blob Storage in chunks.
        This avoids loading the entire file into memory.
        """
        access_token = self.validate_and_acquire_token()
        file_relative_path = self.sharepoint_link_to_relative_path(sharepoint_link)
        headers = {"Authorization": f"Bearer {access_token}"}
        endpoint = f"{self.site_url}/_api/web/GetFileByServerRelativeUrl('{file_relative_path}')/$value"

        # Prepare Azure Blob Storage
        blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        container_client = blob_service_client.get_container_client("hptsapis")
        try:
            container_client.get_container_properties()
        except ResourceNotFoundError:
            container_client.create_container()
        blob_client = container_client.get_blob_client(blob_name)

        # We'll upload as a block blob in chunks
        block_ids = []
        chunk_size = 1 * 1024 * 1024  # 4MB per chunk

        async with httpx.AsyncClient(timeout=120) as client:
            async with client.stream("GET", endpoint, headers=headers) as response:
                if response.status_code != 200:
                    raise Exception(f"Failed to download file from SharePoint. Status code: {response.status_code}")

                track_memory_usage("Before downloading SharePoint file (chunked)")
                chunk_index = 0
                async for chunk in response.aiter_bytes(chunk_size):
                    if not chunk:
                        break
                    # Generate a unique block ID for each chunk
                    block_id = base64.b64encode(uuid.uuid4().bytes).decode('utf-8')
                    blob_client.stage_block(block_id=block_id, data=chunk)
                    block_ids.append(block_id)
                    chunk_index += 1
                    track_memory_usage(f"After uploading chunk {chunk_index} to Azure Blob")
                # Commit all blocks to finalize the blob
                blob_client.commit_block_list(block_ids)
                track_memory_usage("After committing all chunks to Azure Blob")
        return f"Uploaded to Azure {blob_name}"

downloader = SharePointDownloader(
    tenant_id=tenant_id,
    client_id=client_id,
    thumbprint=thumbprint,
    private_key=private_key,
    certificate=certificate,
    site_url=site_url
)





class TestRequest(BaseModel):
    query: str
    provider: Optional[str] = 5
    limit: Optional[bool] = False 
    fields: Optional[List[str]] = None
    sample: Optional[int] = 1

class TestResponse(BaseModel):
    response: Optional[str] = None

## ADDED 
class JiraRequest(BaseModel):
    issue: str

class JiraResponse(BaseModel):
    response: Optional[str] = None
    file_path: Optional[str] = None

####
class JiraRequestComplex(BaseModel):
    issue: str
    source_type: str      # e.g. "file", "sql", "link"
    record_scope: str  # e.g. "all", "changed"

class JiraResponseComplex(BaseModel):
    response: Optional[str] = None
    file_path: Optional[str] = None

class FileUploadResponse(BaseModel):
    job_id: str
    message: str
    status: str


class JobStatus(str, Enum):
    PENDING = "Initiating"
    PROCESSING = "Processing"
    COMPLETED = "Completed"
    FAILED = "Failed"

class JobResponseModel(BaseModel):
    job_id: str
    status: JobStatus
    issue_key: str
    message: str
    file_path: Optional[str] = None
    job_status: Optional[str] = None  # Add this field for status check URL




# WebSocket endpoint for job status updates
@gendata_router.websocket("/ws/{job_id}")
async def websocket_job_status(websocket: WebSocket, job_id: str):
    """WebSocket endpoint for real-time job status updates"""
    await websocket.accept()
    
    # Add client to the connected clients for this job
    if job_id not in connected_clients:
        connected_clients[job_id] = []
    connected_clients[job_id].append(websocket)
    
    try:
        # Send initial status
        job = job_store.find_one({"job_id": job_id})
        if job:
            status_data = {
                "job_id": job_id,
                "status": job.get("status", JobStatus.PENDING),
                "message": job.get("message", "Connected to status updates"),
                "timestamp": datetime.now().isoformat()
            }
            await websocket.send_json(status_data)
        
        # Keep connection alive and handle client messages
        while True:
            try:
                data = await asyncio.wait_for(websocket.receive_text(), timeout=30)
                if data == "ping":
                    await websocket.send_text("pong")
            except asyncio.TimeoutError:
                # Send a keep-alive ping every 30 seconds
                await websocket.send_text("ping")
    
    except WebSocketDisconnect:
        # Remove client when disconnected
        if job_id in connected_clients and websocket in connected_clients[job_id]:
            connected_clients[job_id].remove(websocket)
            # Clean up empty lists
            if not connected_clients[job_id]:
                del connected_clients[job_id]

# Helper function to send updates to all connected clients for a job
async def notify_job_update(job_id: str, status: str, message: str, file_path: Optional[str] = None):
    """Send job status updates to all connected WebSocket clients"""
    if job_id in connected_clients:
        update_data = {
            "job_id": job_id,
            "status": status,
            "message": message,
            "timestamp": datetime.now().isoformat()
        }
        
        if file_path:
            update_data["file_path"] = file_path
            
        # Using gather to send to all clients concurrently
        await asyncio.gather(
            *[client.send_json(update_data) for client in connected_clients[job_id]],
            return_exceptions=True
        )

async def upload_to_azureblob(
    job_id: str,
    blob_name: str,
    file: UploadFile):
    """
    Streams the file upload to Azure Blob Storage without loading the entire file into memory.
    """
    try:
        blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        container_client = blob_service_client.get_container_client("hptsapis")
        try:
            container_client.get_container_properties()
        except ResourceNotFoundError:
            container_client.create_container()
        blob_client = container_client.get_blob_client(blob_name)

        # Use the file.file (a SpooledTemporaryFile) as a stream
        file.file.seek(0)
        blob_client.upload_blob(file.file, overwrite=True)

        # Get file size (seek to end, then back)
        file.file.seek(0, 2)
        file_size_mb = file.file.tell() / (1024 * 1024)
        file.file.seek(0)

        job_store.update_one(
            {"job_id": job_id},
            {
                "original_filename": file.filename,
                "blob_name": blob_name,
                "blob_container": "hptsapis",
                "file_size_mb": file_size_mb,
                "message": "Uploading the trigger file.",
                "status": JobStatus.PROCESSING,
                "updated_at": datetime.now()
            }
        )
        # Optionally notify via websocket
        await notify_job_update(
            job_id,
            JobStatus.COMPLETED,
            "File uploaded to Azure Blob successfully."
        )
        await asyncio.sleep(0)
    except Exception as e:
        job_store.update_one(
            {"job_id": job_id},
            {
                "status": JobStatus.FAILED,
                "message": f"Failed: {str(e)}",
                "updated_at": datetime.now(),
                "error": str(e)
            }
        )
        await notify_job_update(
            job_id,
            JobStatus.FAILED,
            f"Failed to upload file: {str(e)}"
        )
        await asyncio.sleep(0)



@gendata_router.post("/upload-trigger-file")
async def upload_trigger_file(
    file: UploadFile = File(...),
    issue_key: Optional[str] = Form(None),
    background_tasks: BackgroundTasks = BackgroundTasks()
):
    """
    Endpoint to upload a trigger file for processing.
    The file will be saved to Azure Blob storage as a temporary file in the background.
    """
    try:
        job_id = str(uuid.uuid4())
        job_store.insert_job({
            "job_id": job_id,
            "status": JobStatus.PENDING,
            "message": "Preparing file upload",
            "issue_key": issue_key or f"FILE-{job_id[:8]}",
            "created_at": datetime.now(),
            "updated_at": datetime.now(),
        })

        content = await file.read()
        file_size_mb = len(content) / (1024 * 1024)
        blob_name = f"HPPDM_TESTDATA/TEMP/{issue_key}_temp_{job_id}_{file.filename}"

        # Schedule background upload
        background_tasks.add_task(
            upload_to_azureblob,
            job_id,
            blob_name,
            content,
            file.filename,
            file_size_mb,
            issue_key or f"FILE-{job_id[:8]}"
        )

        return FileUploadResponse(
            job_id=job_id,
            message="File upload scheduled. Processing in background.",
            status=JobStatus.PENDING
        )

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to schedule file upload: {str(e)}"
        )



@gendata_router.get("/files/{file_id}/download")
def get_file_for_download(file_id: str):
    """
    Retrieves a file from Azure Blob Storage by its unique identifier and streams it efficiently
    with controlled memory usage (4MB chunks) to handle large files with ~50K rows per batch.
    """
    try:
        print(f"[DEBUG] Starting download request for file ID: {file_id}")
        
        # Find job record by either file_id or job_id
        job = job_store.find_one({"file_id": file_id}) or job_store.find_one({"job_id": file_id})
        
        if not job or not (job.get("file_name") or job.get("file_id")):
            print(f"[DEBUG] No job found with ID: {file_id}")
            raise HTTPException(status_code=404, detail=f"File with ID {file_id} not found")
            
        # Extract blob information
        blob_name = job.get("file_name")
        container_name = job.get("container", "hptsapis")
        
        # If no blob name found, construct one
        if not blob_name:
            region = job.get("region", "CO")
            real_file_id = job.get("file_id", file_id)
            blob_name = f"HPPDM_TESTDATA/TESTDATA/{region}_Defect_testdata_{job.get('issue_key', 'unknown')}_{real_file_id}.txt"
            
        print(f"[DEBUG] Accessing blob: {blob_name} in container {container_name}")
        
        # Create blob client with optimized settings
        blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_name)
        
        # Verify blob exists and get properties
        try:
            blob_properties = blob_client.get_blob_properties()
            total_size = blob_properties.size
            print(f"[DEBUG] Blob found: {blob_name}, Size: {total_size/1024/1024:.2f} MB")
        except Exception as e:
            print(f"[DEBUG] Error accessing blob: {str(e)}")
            raise HTTPException(status_code=404, detail=f"File not found in storage: {str(e)}")
        
        # Define memory-efficient streaming function
        def stream_blob_content():
            # Track total bytes streamed
            downloaded = 0
            chunk_index = 0
            
            # Fixed chunk size for memory control - 16MB per chunk
            chunk_size = 16 * 1024 * 1024
            
            try:
                # Calculate estimated row count for logging
                # Assuming average of 200 bytes per row (rough estimate)
                est_total_rows = total_size / 200
                est_rows_per_chunk = chunk_size / 200
                
                # Create download stream with optimized settings for large files
                download_stream = blob_client.download_blob(
                    max_concurrency=4,  # Reduced concurrency to control memory
                    timeout=3600        # 1 hour timeout for very large files
                )
                
                # Stream in chunks using the built-in chunks method
                for data in download_stream.chunks():
                    # Force garbage collection periodically to control memory
                    if chunk_index % 20 == 0:
                        gc.collect()
                    
                    # Update progress tracking
                    read_bytes = len(data)
                    downloaded += read_bytes
                    progress = (downloaded / total_size) * 100 if total_size > 0 else 0
                    
                    # Log progress at reasonable intervals
                    if chunk_index % 20 == 0 or chunk_index < 2 or downloaded == total_size:
                        est_rows = int(downloaded / 200)
                        print(f"[DEBUG] Streaming chunk {chunk_index+1}: {read_bytes/1024/1024:.2f} MB. "
                              f"Progress: {progress:.1f}% (~{est_rows:,} of ~{int(est_total_rows):,} estimated rows)")
                    
                    chunk_index += 1
                    yield data
                    
                    # Release reference to data to help garbage collector
                    del data
                
                # Verify completeness
                if downloaded < total_size:
                    print(f"[WARNING] Download incomplete! Only received {downloaded}/{total_size} bytes ({(downloaded/total_size)*100:.1f}%)")
                else:
                    print(f"[INFO] Download complete: {downloaded:,} bytes in {chunk_index} chunks")
                    
            except Exception as e:
                import traceback
                error_detail = traceback.format_exc()
                print(f"[ERROR] Stream error: {str(e)}\n{error_detail}")
                # Even in case of error, try to yield something to prevent response hanging
                yield f"Error during file streaming: {str(e)}".encode('utf-8')
            
            finally:
                # Ensure resources are properly cleaned up
                download_stream = None
                gc.collect()
        
        # Derive filename for download
        file_name = blob_name.split('/')[-1] if '/' in blob_name else f"{file_id}.txt"
        
        # Return streaming response
        return StreamingResponse(
            stream_blob_content(),
            media_type="text/plain",
            headers={
                "Content-Disposition": f"attachment; filename={file_name}",
                "Content-Length": str(total_size)
            }
        )
                
    except HTTPException:
        raise
    except Exception as e:
        print(f"[ERROR] File download failed: {str(e)}")
        print(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"Server error while retrieving file: {str(e)}")

@gendata_router.post("/generate-file", response_model=JiraResponseComplex)
def generate_file_endpoint(request: JiraRequestComplex, data: Dict[str, Any] = None):
    """
    Endpoint to generate a file from provided data and save it to Azure Blob Storage
    """
    try:
        # Verify input data exists
        if not data:
            raise ValueError("No data provided for file generation")
        
        # Get region and separator
        region = data.get("region", "CO") if isinstance(data, dict) else "CO"
        known_separators = {
            'WA': '|', 'CO': '|', 'GA': ',', 'HI': '|',
            'MAS': '|', 'NCAL': '|', 'SCAL': '|'
        }
        separator = known_separators.get(region, '|')

        # Convert data to DataFrame if needed
        if isinstance(data, dict):
            # Single dict case
            df = pd.DataFrame([data])
        elif isinstance(data, list):
            # List of dicts case
            df = pd.DataFrame(data)
        elif isinstance(data, pd.DataFrame):
            # Already a DataFrame
            df = data
        else:
            raise ValueError(f"Unsupported data type: {type(data)}")
        
        row_count = len(df)
        
        # Generate and save file using Azure Blob Storage
        file_metadata = generate_and_save_file_to_azure_blob(
            data=df,
            region=region,
            file_name_prefix=f'jira_{request.issue}',
            separator=separator,
            batch_size=20000,
            metadata={
                "issue_key": request.issue,
                "region": region,
                "row_count": row_count
            }
        )
        
        # Create download URL for the API response
        download_url = f"/api/task/files/{file_metadata['file_id']}/download"
        
        return JiraResponseComplex(
            response=f"File generated successfully. Contains {row_count} records.",
            file_path=download_url
        )
        
    except Exception as e:
        raise HTTPException(
            status_code=500, 
            detail=f"Error generating file: {str(e)}"
        )

async def process_defect_extraction(
    job_id: str,
    issue_key: str,
    file: str,
    source_type: str,
    record_scope: str
):
    """
    Background task to process Jira defect extraction and generate test data files
    with real-time WebSocket status updates
    """
    track_memory_usage("Starting defect extraction process")

    #print('***********************************************', file)
    
    try:
        # Update job status to processing
        job_store.update_one(
            {"job_id": job_id},
            {"status": JobStatus.PROCESSING, 
             "message": "Starting defect extraction", 
             "updated_at": datetime.now()}
        )
        # Send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, "Starting defect extraction")
        await asyncio.sleep(0)
        # Get Jira defect
        await notify_job_update(job_id, JobStatus.PROCESSING, "Fetching Jira issue details")
        await asyncio.sleep(0)
        jira_defect = get_jira_defect(jira_key=issue_key)
        jira_defect_text = f"Summary: {jira_defect['summary']} \nDescription: {jira_defect['description']}"
        
        # Update job status with info
        job_store.update_one(
            {"job_id": job_id},
            {"message": "Analyzing Jira defect content", 
             "updated_at": datetime.now()}
        )
        # Send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, "Analyzing Jira defect content")
        await asyncio.sleep(0)
        # Process with LLM to extract structured data
        track_memory_usage("Before LLM processing")
        defect_chain = LLMChain(llm=llm, prompt=JIRA_DEFECT_Complex)
        defect_text = defect_chain.invoke({"jira_extract": jira_defect_text})
        defect_map = defect_text['text']
        track_memory_usage("After LLM processing")

        print(defect_map)
        # Send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, "Structured data extracted successfully")
        await asyncio.sleep(0)
        # Parse the structured data
        parsed_json = json.loads(defect_map)
        extracted_data = [{key: value for key, value in item.items()} for item in parsed_json]
        extracted_keys = [list(item.keys()) for item in extracted_data]
        flattened_keys = list(set(key for sublist in extracted_keys for key in sublist))
        
        print(f"Extracted keys: {flattened_keys}")
        
        # Add tracking for region data fetch which is likely memory intensive
        regions = [item.get("Region") for item in extracted_data if "Region" in item]
        region = regions[0] if regions else "CO"
        track_memory_usage(f"Before fetching data for region: {region}")

        # Region-specific configurations
        known_separators = {
            'WA': '|', 'CO': '|', 'GA': ',', 'HI': '|',
            'MAS': '|', 'NCAL': '|', 'SCAL': '|'
        }
        
        
        known_encodings = {
            'WA': 'utf8', 'CO': 'latin1', 'GA': 'latin-1',
            'HI': 'Windows-1252', 'MAS': 'ascii', 'NCAL': 'utf-8', 
            'NW': 'Windows-1252', 'SCAL': 'utf-8'
        }

        collection_region = {
            'WA': 'WA_batch', 'CO': 'CO_batch', 'GA': 'GA_batch',
            'HI': 'HI_batch', 'MAS': 'MAS_batch', 'NCAL': 'NCAL_batch',
            'NW': 'NW_batch', 'SCAL': 'SCAL_batch'
        }

        table_region = {
            'WA': 'STAGE_WA_ALL', 'CO': 'STAGE_CO_ALL', 'GA': 'STAGE_GA_ALL',
            'HI': 'STAGE_HI_ALL', 'MAS': 'STAGE_MAS_ALL', 'NCAL': 'STAGE_NCAL_ALL',
            'NW': 'STAGE_NW_ALL', 'SCAL': 'STAGE_SCAL_ALL'
        }

        providernpi_column_region = {
            'WA': '96-Pvd_NPI', 'CO': '96-Pvd_NPI', 'GA': 'NPI',
            'HI': 'provnpi', 'MAS': 'ProvNPI', 'NCAL': '96-Pvd_NPI', 
            'SCAL': '96-Pvd_NPI', 'NW': 'Provider NPI'
        }

        identifier_column_region = {
            'WA': '0-Identifier', 'CO': '0-Identifier', 'GA': 'Provider ID',
            'HI': 'Identifier', 'MAS': 'Identifier', 'NCAL': '0-Identifier',
            'SCAL': '0-Identifier', 'NW': 'Identifier'
        }

        sql_identifier_column_region = {
            'WA': 'IDENTIFIER', 'CO': 'IDENTIFIER', 'GA': '',
            'HI': 'IDENTIFIER', 'MAS': 'IDENTIFIER', 'NCAL': 'IDENTIFIER',
            'SCAL': 'IDENTIFIER', 'NW': 'IDENTIFIER'
        }

        sql_pvdnpi_column_region = {
            'WA': 'PVD_NPI', 'CO': 'PVD_NPI', 'GA': 'NPI',
            'HI': 'PROVNPI', 'MAS': 'PROVIDER_NPI', 'NCAL': 'PVD_NPI',
            'SCAL': 'PVD_NPI', 'NW': 'PROVIDER_NPI'
        }
        
        # Get region and send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, f"Processing data for region: {region}")
        await asyncio.sleep(0)
        # Get region-specific settings
        separator = known_separators.get(region, '|')
        encoding = known_encodings.get(region, 'utf-8')
        provider_npi_column = providernpi_column_region.get(region, '96-Pvd_NPI')
        identifier_column = identifier_column_region.get(region, '0-Identifier')

        job_store.update_one(
            {"job_id": job_id},
            {"message": "Determining region", "updated_at": datetime.now()}
        )
        
        # Get region and send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, f"Processing data for region: {region}")  
        await asyncio.sleep(0)
        # Get region-specific settings
        separator = known_separators.get(region, '|')
        encoding = known_encodings.get(region, 'utf-8')
        provider_npi_column = providernpi_column_region.get(region, '96-Pvd_NPI')
        identifier_column = identifier_column_region.get(region, '0-Identifier')

        # Determine issue type
        job_store.update_one(
            {"job_id": job_id},
            {"message": "Determining issue type", "updated_at": datetime.now()}
        )
        # Send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, "Determining issue type")
        await asyncio.sleep(0)
        issue_type_extract = LLMChain(llm=llm, prompt=JIRA_ISSUE_TYPE)
        issue_type = issue_type_extract.invoke({"jira_desc": jira_defect_text})['text']
        
        job_store.update_one(
            {"job_id": job_id},
            {"$set": {"message": f"Processing as {issue_type} issue", "updated_at": datetime.now()}}
        )
        await notify_job_update(job_id, JobStatus.PROCESSING, f"Processing as {issue_type} issue")
        await asyncio.sleep(0)
        # Process according to issue type
        if issue_type == 'Data Correction':

            db_database = global_config.EPDM_DATABASE
            await notify_job_update(job_id, JobStatus.PROCESSING, "Starting data correction process")
            await asyncio.sleep(0)
            df_defect = pd.DataFrame(parsed_json)
            df_defect.columns = df_defect.columns.map(lambda col: str(col).strip())
            #df_defect[provider_npi_column] = df_defect[provider_npi_column].astype(int)
            df_defect[provider_npi_column] = df_defect[provider_npi_column].astype(str).str.strip()

            provider_npis = df_defect[provider_npi_column].to_list()

            await notify_job_update(job_id, JobStatus.PROCESSING, f"Fetching region data for {region}")
            await asyncio.sleep(0)
            region = region.upper().replace('KP','')

            provider_npis_str = '(' + ','.join(map(str, provider_npis)) + ')'
            pvd_npi_sql = sql_pvdnpi_column_region.get(region, 'PVD_NPI')
            sql_query =  f"SELECT * FROM {db_database}.epdm.{table_region.get(region)} WHERE {pvd_npi_sql} IN {provider_npis_str}"

            
            if source_type == 'SQL':
                 df_csv = await region_data_sql_db(
                     region= region,
                     sql_table_name = table_region.get(region),
                     provider_npi_column= provider_npi_column,
                     sql_query = sql_query, 
                 ) 

            else:
               # print("**************************************************", file)
                df_csv = await region_data_from_file(  file_path=file,
                     provider_npi_column= provider_npi_column,
                     provider_npis= provider_npis,
                     region= region,
                     notify_job_update_func=notify_job_update,
                     job_id=job_id
                )          

            await notify_job_update(job_id, JobStatus.PROCESSING, "Processing data correction values")
            await asyncio.sleep(0)

            all_columns = df_csv.columns.tolist()
            df_csv.columns = df_csv.columns.map(lambda col: str(col).strip())

            df_defect[provider_npi_column] = df_defect[provider_npi_column].astype(str)
            df_defect = df_defect.groupby(provider_npi_column).agg(lambda x: next((i for i in x if pd.notnull(i) and i != ''), '')).reset_index()


            df_result = df_defect.copy()
            remaining_columns = [col for col in df_csv.columns if col not in df_defect.columns]
            
            if provider_npi_column not in remaining_columns:
                remaining_columns.append(provider_npi_column)

            df_csv = df_csv.apply(lambda col: col.map(lambda x: str(x).strip() if pd.notnull(x) else x))

            df_csv[provider_npi_column] = df_csv[provider_npi_column].apply(
                lambda x: str(int(float(x))).strip() if pd.notnull(x) and str(x).replace('.', '', 1).isdigit() else str(x).strip()
            )
            df_csv[provider_npi_column] = df_csv[provider_npi_column].astype(str).str.strip()
        #    df_defect[provider_npi_column] = df_defect[provider_npi_column].astype(str).str.strip()

            df_result_all = df_result.merge(df_csv[remaining_columns], how='left', on=provider_npi_column)

            # append rows from df_result_join to df_csv 

            df_result_all = df_result_all[df_csv.columns.tolist()]

            #print('********************************************',df_result_all)

            await notify_job_update(job_id, JobStatus.PROCESSING, "Data correction processing complete")
            await asyncio.sleep(0)
            # Generate and save the final file
            await notify_job_update(job_id, JobStatus.PROCESSING, "Preparing to save generated file")
            await asyncio.sleep(0)

            if source_type == 'SQL':
                df_result_all = df_result_all.drop(df_result_all.columns[0], axis=1)
        
            file_metadata = generate_and_save_file_to_azure_blob(
                data=df_result_all,
                region=region,
                file_name_prefix=f"Defect_testdata_{issue_key}",
                batch_size=20000,
                metadata={
                    "issue_key": issue_key,
                    "issue_type": issue_type,
                    "job_id": job_id
                }
            )

            if  record_scope.upper() == 'ALL':
                if source_type == 'SQL': 
                   # print("************************************************** SQL_ALL")
                    await notify_job_update(job_id, JobStatus.PROCESSING, "Appending additional data from query")
                    await asyncio.sleep(0)
                    additional_data_query = f"SELECT * FROM {db_database}.epdm.{table_region.get(region)} WHERE CAST({pvd_npi_sql} AS VARCHAR) NOT IN {provider_npis_str}"
                    
                    track_memory_usage("After preparing SQL query, before executing append operation")
                    # Append the regional data to the same blob
                    append_result = await query_region_and_append_to_azure_blob(
                    connection_string=global_config.AZURE_BLOB_STRING,
                    container_name="hptsapis",
                    blob_name=file_metadata["file_name"],
                    region=region,
                    sql_query= additional_data_query,  # Optional custom query
                    batch_size=20000,  # Changed batch size to 20000
                    separator = separator,
                    include_header=False,  # Don't include header since the file already has one
                    log_progress=True,
                    notify_job_update_func=notify_job_update,
                    job_id=job_id
                    )
                else:

                    await notify_job_update(job_id, JobStatus.PROCESSING, "Appending additional data from file")
                    await asyncio.sleep(0)
                    # Append the regional data to the same blob
                  #  print("************************************************** ALL_FILE")
                    append_result = await append_new_records_from_blob(
                                    connection_string=global_config.AZURE_BLOB_STRING,
                                    container_name="hptsapis",
                                    blob_name=file_metadata["file_name"],
                                    temp_blob_path=file,
                                    df_result_all=df_result_all,  # <-- must be available in your scope
                                    provider_npi_column=provider_npi_column,
                                    separator=separator,
                                    encoding=encoding,
                                    batch_size=20000,
                                    include_header= False,
                                    log_progress= True,
                                    notify_job_update_func= notify_job_update,
                                    job_id=job_id
                                )

            # Check if file metadata is valid
            if file_metadata and "file_id" in file_metadata and "file_name" in file_metadata:
                await notify_job_update(
                    job_id,
                    JobStatus.COMPLETED,
                    "File processing completed successfully",
                    f"/api/task/files/{file_metadata['file_id']}/download"
                )
                await asyncio.sleep(0)
            else:
                raise ValueError("Failed to generate file metadata for blob storage")

            
        elif issue_type == 'Scenarios':

            db_database = global_config.EPDM_DATABASE
            await notify_job_update(job_id, JobStatus.PROCESSING, "Starting scenario processing")
            await asyncio.sleep(0)
            region = region.upper().replace('KP','')
            await notify_job_update(job_id, JobStatus.PROCESSING, f"Fetching sample data for region {region}")
            await asyncio.sleep(0)
            pvd_npi_sql = sql_pvdnpi_column_region.get(region, 'PVD_NPI')
            identifier_sql = sql_identifier_column_region.get(region, 'IDENTIFIER')

            sql_query =  f"SELECT TOP 20000 * FROM {db_database}.epdm.{table_region.get(region)} WHERE {identifier_sql} = 'I' AND {pvd_npi_sql} IS NOT NULL"
            
            if source_type == 'SQL':

                df_all = await region_data_sql_db(
                     region= region,
                     sql_table_name = table_region.get(region),
                     provider_npi_column= provider_npi_column,
                     sql_query = sql_query,
                ) 

            else:
                df_all = await region_data_from_file(  file_path=file,
                     provider_npi_column= provider_npi_column,
                     num_rows_to_get=2000,
                     region= region,
                     identifier_column_region = identifier_column_region.get(region, ''),
                     notify_job_update_func=notify_job_update,
                     job_id=job_id
                )          
            

            sample_data = df_all[df_all[identifier_column] == 'I']

            await notify_job_update(job_id, JobStatus.PROCESSING, "Preparing data for scenario generation")
            await asyncio.sleep(0)
            all_columns = sample_data.columns.tolist()
            selected_columns = [col for col in flattened_keys if col in sample_data.columns]
            
            # Check if provider_npi_column exists in the dataframe before selecting it
            if provider_npi_column in sample_data.columns:
                selected_columns.append(provider_npi_column)
                
                # Handle duplicated columns by selecting distinct columns only
                sample_data = sample_data[selected_columns].drop_duplicates()
                sample_data = sample_data.dropna(how='all')
                
                # Convert provider_npi_column to string to ensure it's scalar
                sample_data[provider_npi_column] = sample_data[provider_npi_column].astype(str)
                
                # Check for and fix any duplicate column names
                if sample_data.columns.duplicated().any():
                    sample_data = sample_data.loc[:, ~sample_data.columns.duplicated()]
                
                # Now do the groupby operation
                try:
                    sample_data = sample_data.groupby(provider_npi_column).agg(
                        lambda x: '||'.join(x.astype(str).dropna().drop_duplicates())
                    ).reset_index()
                    
                    sample_values = sample_data[~sample_data[provider_npi_column].isna()].sample(n=2000, replace=True)
                except Exception as e:
                    await notify_job_update(job_id, JobStatus.PROCESSING, f"Warning: Grouping failed - {str(e)}")
                    await asyncio.sleep(0)
                    # Handle the failure by skipping the groupby and just using sample rows
                    sample_values = sample_data.sample(n=2000, replace=True)
            else:
                # If provider_npi_column doesn't exist, just use the selected columns without grouping
                await notify_job_update(job_id, JobStatus.PROCESSING, f"Warning: Provider NPI column '{provider_npi_column}' not found")
                await asyncio.sleep(0)
                sample_data = sample_data[selected_columns].drop_duplicates()
                sample_data = sample_data.dropna(how='all')
                sample_values = sample_data.sample(n=2000, replace=True)

            await notify_job_update(job_id, JobStatus.PROCESSING, "Generating test mappings")
            await asyncio.sleep(0)
            test_generation = LLMChain(llm=llm, prompt=GENERATE_TEST_MAP_COMPLEX)
            user_query = "Generate test data as for all the senario mapping only for the fileds that are mentioned in the sample values. DO NOT INCLUDE ANY OTHER columns."
            senario_mapping = extracted_data
            complete_map_test_data = test_generation.invoke({
                "data_mapping": senario_mapping, 
                "user_query": user_query, 
                "sample_value": sample_values, 
                "sel_columns": selected_columns, 
                "provider_npi_column": provider_npi_column
            })['text']

            await notify_job_update(job_id, JobStatus.PROCESSING, "Generating test data")
            await asyncio.sleep(0)
            test_generation_data = LLMChain(llm=llm, prompt=GENERATE_TEST_DATA_COMPLEX)
            complete_test_data = test_generation_data.invoke({
                "data_mapping_row": complete_map_test_data, 
                "sample_value": sample_values, 
                "provider_npi_column": provider_npi_column
            })['text']

            await notify_job_update(job_id, JobStatus.PROCESSING, "Processing generated test data")
            await asyncio.sleep(0)

            parsed_json = extract_json(complete_test_data)
            parsed_json = map_json_records_split(parsed_json)
            
            df_result = pd.DataFrame(parsed_json)
           # print('*****************************************************', df_result.shape)
            remaining_columns = [col for col in all_columns if col not in df_result.columns] + [provider_npi_column]

            #df_result_all = pd.concat([df_result, pd.DataFrame(columns=remaining_columns, index=df_result.index)], axis=1)
            df_result_all = df_result.merge(df_all[remaining_columns], on=provider_npi_column, how='left')

           # print (df_result.shape, df_all.shape, df_result_all.shape)

            
            df_result_all = df_result_all[df_all.columns.tolist()]

            # Add memory tracking before creating the file
            track_memory_usage("Before creating new Azure blob file")

            #print('**************************************************',df_result_all[df_result.columns].head())
            #Create a new file
            if source_type == 'SQL':

                stage_index_str = df_result_all['STAGE_Index'].unique().tolist()
                stage_index_str = '(' + ','.join(map(str, stage_index_str)) + ')'
                additional_data_query = f"""
                    SELECT * FROM {db_database}.epdm.{table_region.get(region)} 
                    WHERE STAGE_{region}_ALL_IK NOT IN {stage_index_str}
                """
                df_result_all = df_result_all.drop(df_result_all.columns[0], axis=1)

            file_metadata = generate_and_save_file_to_azure_blob(
            data = df_result_all,
            region=region,
            file_name_prefix=f"Defect_testdata_{issue_key}",
            metadata={
             "issue_key": issue_key,
             "issue_type": issue_type,
             "job_id": job_id
            }
            )

            track_memory_usage("After creating new Azure blob file")

            # Check if file metadata is valid
            if file_metadata and "file_id" in file_metadata and "file_name" in file_metadata:
                await notify_job_update(
                    job_id,
                    JobStatus.COMPLETED,
                    "File processing completed successfully",
                    f"/api/task/files/{file_metadata['file_id']}/download"
                )
                await asyncio.sleep(0)
            else:
                raise ValueError("Failed to generate file metadata for blob storage")

            await notify_job_update(job_id, JobStatus.PROCESSING, "Scenario processing complete")
            await asyncio.sleep(0)

            if record_scope.upper() == 'ALL':
                if source_type == 'SQL':
                   
                    track_memory_usage("After preparing SQL query, before executing append operation")
                    # Append the regional data to the same blob
                    append_result = await query_region_and_append_to_azure_blob(
                    connection_string=global_config.AZURE_BLOB_STRING,
                    container_name="hptsapis",
                    blob_name=file_metadata["file_name"],
                    region=region,
                    sql_query= additional_data_query,  # Optional custom query
                    batch_size=20000,  # Changed batch size to 20000
                    separator = separator,
                    include_header=False,  # Don't include header since the file already has one
                    log_progress=True,
                    notify_job_update_func=notify_job_update,
                    job_id=job_id
                    )

                    track_memory_usage("After writting additional data to Azure blob")
                else:    
                    # Append the regional data to the same 
                   # print('************************************************** ALL_FILE')
                    append_result = await append_new_records_from_blob(
                        connection_string=global_config.AZURE_BLOB_STRING,
                        container_name="hptsapis",
                        blob_name=file_metadata["file_name"],
                        temp_blob_path=file,
                        df_result_all=df_result_all,  # <-- must be available in your scope
                        provider_npi_column=provider_npi_column,
                        separator=separator,
                        encoding=encoding,
                        batch_size=20000,
                        include_header=False,  # Don't include header since the file already has one
                        log_progress=True,
                        notify_job_update_func=notify_job_update,
                        job_id=job_id
                    )
                    track_memory_usage("After writting additional data to Azure blob")


                if not append_result:
                    raise ValueError("Failed to append regional data to Azure blob")

        elif issue_type == 'Transformation':
            await notify_job_update(job_id, JobStatus.PROCESSING, "Starting transformation processing")
            await asyncio.sleep(0)
            region = region.upper().replace('KP','')
            db_database = global_config.EPDM_DATABASE
            
            # Parse transformation details first (this is lightweight)
            await notify_job_update(job_id, JobStatus.PROCESSING, "Parsing transformation details")
            await asyncio.sleep(0)
            test_generation_transformation = LLMChain(llm=llm, prompt=PARSE_COLUMN_TRANSFORMATION)
            transformation_result = test_generation_transformation.invoke({"jira": jira_defect_text})['text']
            
            # Extract transformation details
            transformation_details = extract_transformation_details(transformation_result)
            source_column = transformation_details.get("source_column")
            target_column = transformation_details.get("target_column")
            new_column_name = transformation_details.get("new_column_name")
            



            
            if not source_column or not (target_column or new_column_name):
                raise ValueError("Could not extract valid source and target columns for transformation")

            await notify_job_update(
                job_id,
                JobStatus.PROCESSING,
                f"Transforming from {source_column} to {target_column or new_column_name}"
            )
            await asyncio.sleep(0)
            # Create blob file with unique identifier
            unique_id = str(uuid.uuid4())
            timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
            blob_name = f"HPPDM_TESTDATA/TESTDATA/{region}_Defect_testdata_{issue_key}_{unique_id[:8]}.txt"
            
            # Create blob service client
            blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
            
            container_client = blob_service_client.get_container_client("hptsapis")
            
            # Ensure container exists
            try:
                container_client.get_container_properties()
            except ResourceNotFoundError:
                container_client.create_container()
            
            table_name = table_region.get(region)
            if not table_name:
                raise ValueError(f"No SQL table mapping found for region: {region}")
            
            provider_npi_column = providernpi_column_region.get(region)
            separator = known_separators.get(region, '|')
            
            # Process in batches to minimize memory usage
            batch_size = 20000  # Process 20k rows at a time
            offset = 0
            total_rows_processed = 0
            is_first_batch = True
            
            if source_type == 'SQL':
                await notify_job_update(
                    job_id,
                    JobStatus.PROCESSING,
                    f"Fetching data from SQL table {table_name} for region {region}"
                )
                await asyncio.sleep(0)
                while True:
                    track_memory_usage(f"Before processing batch at offset {offset}")
                    
                    # Update job status
                    await notify_job_update(
                        job_id, 
                        JobStatus.PROCESSING, 
                        f"Processing batch starting at offset {offset}, {total_rows_processed} rows processed"
                    )
                    await asyncio.sleep(0)
                    
                    # SQL query for this batch
                    stage_index = f"STAGE_{region}_ALL_IK"
                    batch_sql = f"""
                        SELECT * FROM {db_database}.epdm.{table_name} 
                        ORDER BY {stage_index}
                        OFFSET {offset} ROWS FETCH NEXT {batch_size} ROWS ONLY
                    """
                    
                    # Get batch data
                    batch_data =await region_data_sql_db(
                        region=region,
                        sql_table_name=table_name,
                        provider_npi_column=provider_npi_column,
                        sql_query=batch_sql,
                    )
                    
                    # Check if we got data - FIX: properly handle DataFrame comparison
                    if batch_data is None or \
                    (not isinstance(batch_data, pd.DataFrame) and batch_data == "FAILED") or \
                    (isinstance(batch_data, pd.DataFrame) and batch_data.empty):
                        break
                        
                    # Apply transformation to this batch
                    if source_column in batch_data.columns:
                        if target_column:
                            batch_data[target_column] = batch_data[source_column]
                            
                            if new_column_name:
                                batch_data = batch_data.rename(columns={target_column: new_column_name})
                        else:
                            # If target column doesn't exist, create it with new_column_name
                            batch_data[new_column_name] = batch_data[source_column]
                    else:
                        raise ValueError(f"Source column '{source_column}' not found in dataset")
                    
                    # Write this batch to blob
                    batch_rows = len(batch_data)
                    total_rows_processed += batch_rows
                    
                    # Append to blob file
                    result = append_batch_to_azure_blob(
                        batch_data= batch_data.drop(batch_data.columns[0], axis=1),
                        connection_string=global_config.AZURE_BLOB_STRING,
                        container_name="hptsapis",
                        blob_name=blob_name,
                        create_if_not_exists=is_first_batch,
                        separator=separator,
                        include_header=is_first_batch,
                        log_progress=True
                    )
                    
                    if not result:
                        raise ValueError(f"Failed to write batch at offset {offset} to blob")
                        
                    # No longer first batch after the first write
                    is_first_batch = False
                    
                    # Update offset for next batch
                    offset += batch_size
                    
                    # Check if this was the last batch (less than requested rows)
                    if batch_rows < batch_size:
                        break
                        
                    # Clear memory
                    del batch_data
                    gc.collect()
                    track_memory_usage(f"After processing batch at offset {offset}", force_gc=True)
            else:
                # BLOB/FILE: Read in batches, transform, write in batches
                await notify_job_update(
                    job_id, JobStatus.PROCESSING,
                    f"Reading and transforming data from blob file {file}"
                )
                await asyncio.sleep(0)
                blob_client = blob_service_client.get_blob_client(container="hptsapis", blob=file)
                download_stream = blob_client.download_blob()
                content = io.StringIO(download_stream.readall().decode(encoding, errors='replace'))
                for chunk in pd.read_csv(content, sep=separator, chunksize=batch_size, dtype=str, low_memory=False, on_bad_lines='skip'):
                    # Clean column names
                    chunk.columns = chunk.columns.str.strip()
                    # Apply transformation
                    if source_column in chunk.columns:
                        if target_column:
                            chunk[target_column] = chunk[source_column]
                            if new_column_name:
                                chunk = chunk.rename(columns={target_column: new_column_name})
                        else:
                            chunk[new_column_name] = chunk[source_column]
                    else:
                        raise ValueError(f"Source column '{source_column}' not found in uploaded file")
                    batch_rows = len(chunk)
                    total_rows_processed += batch_rows
                    result = append_batch_to_azure_blob(
                        batch_data=chunk,
                        connection_string=global_config.AZURE_BLOB_STRING,
                        container_name="hptsapis",
                        blob_name=blob_name,
                        create_if_not_exists=is_first_batch,
                        separator=separator,
                        include_header=is_first_batch,
                        log_progress=True
                    )
                    if not result:
                        raise ValueError(f"Failed to write batch at offset {offset} to blob")
                    is_first_batch = False
                    offset += batch_size
                    if batch_rows < batch_size:
                        break
                    del chunk
                    gc.collect()
                    track_memory_usage(f"After processing batch at offset {offset}", force_gc=True)

            # Create file metadata for the completed file
            file_metadata = {
                "file_id": unique_id,
                "file_name": blob_name,
                "blob_url": f"https://hptsapis.blob.core.windows.net/hptsapis/{blob_name}",
                "container": "hptsapis",
                "created_at": datetime.now().isoformat(),
                "separator": separator,
                "encoding": encoding,
                "success": True,
                "region": region,
                "row_count": total_rows_processed,
                "issue_key": issue_key,
                "issue_type": issue_type,
                "job_id": job_id
            }

            await notify_job_update(
                job_id,
                JobStatus.PROCESSING,
                f"Transformation complete - processed {total_rows_processed} total rows"
            )
            await asyncio.sleep(0)
            
        elif issue_type == 'Free Style':
            await notify_job_update(job_id, JobStatus.PROCESSING, "Starting free style processing")
            await asyncio.sleep(0)
            region = region.upper().replace('KP','')
            await notify_job_update(job_id, JobStatus.PROCESSING, f"Fetching sample data for region {region}")
            await asyncio.sleep(0)
            sql_query =  f"SELECT TOP 2000 * FROM {db_database}.epdm.{table_region.get(region)}"
            
            sample_data = await region_data_sql_db(
                    region= region,
                    sql_table_name = table_region.get(region),
                    provider_npi_column= provider_npi_column,
                    sql_query = sql_query,
                ) 
            
            all_columns = sample_data.columns.tolist()
            selected_columns = [col for col in flattened_keys if col in sample_data.columns]
            selected_columns.append(provider_npi_column)
            
            test_generation_free = LLMChain(llm=llm, prompt=GENERATE_TEST_FREE)
            #sample_value = sample_data[selected_columns].drop_duplicates().sample(n=1000)
            sample_values_dict = sample_data[selected_columns].drop_duplicates().sample(n=1000).to_dict(orient='records')

            await notify_job_update(job_id, JobStatus.PROCESSING, "Generating custom test data")
            await asyncio.sleep(0)
            complete_test_data = test_generation_free.invoke({
                "freesenario": jira_defect_text, 
                "sample_value": sample_values_dict, 
                "sel_columns": [col.strip() for col in selected_columns], 
                "provider_npi_column": provider_npi_column
            })['text']

            await notify_job_update(job_id, JobStatus.PROCESSING, "Processing generated test data")
            await asyncio.sleep(0)
            parsed_json = extract_json(complete_test_data)
            if parsed_json:
                df_result = pd.DataFrame(parsed_json)
                remaining_columns = [col for col in all_columns if col not in df_result.columns]
                remaining_columns.append(provider_npi_column)
                df_result_all = df_result.merge(sample_data[remaining_columns], on=provider_npi_column, how='inner')
            else:
                df_result_all = pd.DataFrame()

            await notify_job_update(job_id, JobStatus.PROCESSING, "Free style processing complete")
            await asyncio.sleep(0)
        else:
            raise ValueError(f"Unsupported issue type: {issue_type}")
        

        if issue_type == 'Transformation':
            # For transformation, we already have total_rows_processed
            await notify_job_update(
                job_id, 
                JobStatus.PROCESSING, 
                f"File generated with {total_rows_processed} records"
            )
            await asyncio.sleep(0)
        else:
            # For other issue types that define df_result_all
            await notify_job_update(
                job_id, 
                JobStatus.PROCESSING, 
                f"File generated with {len(df_result_all)} records"
            )
            await asyncio.sleep(0)

        # Update job status to completed
        job_store.update_one(
            {"job_id": job_id},
            {      "status": JobStatus.COMPLETED, 
                    "message": "File generation completed successfully",
                    "updated_at": datetime.now(),
                    "completed_at": datetime.now(),
                    "file_id": file_metadata["file_id"],
                    "file_name": file_metadata["file_name"],
                    "blob_url": file_metadata.get("blob_url"),
                    "container": file_metadata.get("container", "hptsapis"),
                    "file_path": f"/api/task/files/{file_metadata['file_id']}/download",
                    "row_count": total_rows_processed if issue_type == 'Transformation' else len(df_result_all)
                }
        )
        
        # Send final completion notification with file path
        await notify_job_update(
            job_id,
            JobStatus.COMPLETED,
            "File generation completed successfully",
            f"/api/task/files/{file_metadata['file_id']}/download"
        )
        await asyncio.sleep(0)
    except Exception as e:
        print(f"Error in background processing: {str(e)}")
        # Update job status to failed
        job_store.update_one(
            {"job_id": job_id},
            {
                    "status": JobStatus.FAILED, 
                    "message": f"Failed: {str(e)}",
                    "updated_at": datetime.now(),
                    "error": str(e)
            }
        )
        
        # Send failure notification
        try:
            await notify_job_update(job_id, JobStatus.FAILED, f"Failed: {str(e)}")
            await asyncio.sleep(0)
        except:
            pass  # If WebSocket notification fails during error handling, continue

@gendata_router.post("/reqcomplex", response_model=JobResponseModel)
async def defect_extract_async(
    issue: str = Form(...),
    file: UploadFile = File(None),
    sharepointlink: str = Form(None), 
    source_type: str = Form(...),
    record_scope: str = Form(...),
    background_tasks: BackgroundTasks = BackgroundTasks(),
    authorization: str = Header(None)
):
    """
    Start asynchronous Jira defect extraction with file upload to Azure Blob
    """
    start_time = time.time()
    track_memory_usage("Starting defect extraction request with file upload")
    
    try:
        issue_key = issue.strip()
        job_id = str(uuid.uuid4())
        job_record = {
            "job_id": job_id,
            "status": JobStatus.PENDING,
            "message": "Job created. Awaiting data processing.",
            "issue_key": issue_key,
            "created_at": datetime.now(),
            "updated_at": datetime.now()
        }
        # 1. Immediate response: Job created
        job_store.insert_job(job_record)

        await notify_job_update(
            job_id,
            JobStatus.PENDING,
            "Job created. Awaiting data processing."
        )
        await asyncio.sleep(0)

        status_url = f"/api/task/reqcomplex/status/{job_id}"

        # Prepare parameters for background processing
        blob_name = None
        if file is not None:
            blob_name = f"HPPDM_TESTDATA/TEMP/temp_{issue_key}_{job_id}_{file.filename}"
        # Upload to Azure Blob Storage immediately (while file is open)
            await upload_to_azureblob(
            job_id=job_id,
            blob_name=blob_name,
            file=file,
            )
        elif source_type.lower() == "link" and sharepointlink:
            blob_name = f"HPPDM_TESTDATA/TEMP/temp_{issue_key}_{job_id}_sharepointfile.txt"

        # Schedule all heavy work as background tasks
        background_tasks.add_task(
            defect_extract_background,
            job_id=job_id,
            issue_key=issue_key,
            sharepointlink=sharepointlink,
            source_type=source_type,
            record_scope=record_scope,
            blob_name=blob_name
        )

        # Return immediately so client gets instant feedback
        return JobResponseModel(
            job_id=job_id,
            status=JobStatus.PENDING,
            issue_key=issue_key,
            message="Job created. Awaiting data processing.",
            job_status=status_url
        )

    except Exception as e:
        print(f"[ERROR] Failed to start defect extraction: {str(e)}")
        print(traceback.format_exc())
        raise HTTPException(
            status_code=500,
            detail=f"Failed to start defect extraction: {str(e)}"
        )

# Helper function for background processing
async def defect_extract_background(
    job_id: str,
    issue_key: str,
    blob_name: str,
    sharepointlink: str,
    source_type: str,
    record_scope: str
):
    try:
        # SharePoint download (if present)
        if source_type.lower() == "link" and sharepointlink:

            await notify_job_update(
                job_id,
                JobStatus.PROCESSING,
                "Downloading file from SharePoint link"
            )
            await asyncio.sleep(0)
            await downloader.download_file_from_sharepoint(
                sharepoint_link=sharepointlink,
                blob_name=blob_name
            )
            await notify_job_update(
                job_id,
                JobStatus.PROCESSING,
                "SharePoint file uploaded to Azure Blob"
            )
            await asyncio.sleep(0)

        # SQL source (just status update)
        if source_type.lower() == "sql":
            await notify_job_update(
                job_id,
                JobStatus.PROCESSING,
                "Processing with SQL data source"
            )
            await asyncio.sleep(0)

        # Start main processing
        await process_defect_extraction(
            job_id=job_id,
            issue_key=issue_key,
            file=blob_name,
            source_type=source_type,
            record_scope=record_scope
        )
    except Exception as e:
        print(f"[ERROR] Background defect extraction failed: {str(e)}")
        try:
            await notify_job_update(
                job_id,
                JobStatus.FAILED,
                f"Failed in background processing: {str(e)}"
            )
            await asyncio.sleep(0)
        except:
            pass

@gendata_router.get("/reqcomplex/status/{job_id}", response_model=JobResponseModel)
def check_job_status(job_id: str):
    """
    Check the status of a defect extraction job
    """
    try:
        # Find job in database
        job = job_store.find_one({"job_id": job_id})
        
        if not job:
            raise HTTPException(
                status_code=404,
                detail=f"Job with ID {job_id} not found"
            )
        
        # Prepare response based on job status
        response = JobResponseModel(
            job_id=job_id,
            status=JobStatus(job["status"]),
            issue_key=job.get("issue_key", ""),
            message=job.get("message", f"Job is {job['status']}"),
            job_status=f"/api/task/reqcomplex/status/{job_id}" 
        )
        
        # If job is completed, include file download path
        if job.get("status") == JobStatus.COMPLETED:
            # Use stored file_path directly if available
            if job.get("file_path"):
                response.file_path = job.get("file_path")
            # Fallback to constructing it from file_id if needed
            elif job.get("file_id"):
                response.file_path = f"/api/task/files/{job['file_id']}/download"
                
            response.message = "File is ready for download"
        
        # If job failed, include error message
        if job.get("status") == JobStatus.FAILED and job.get("error"):
            response.message = f"Job failed: {job['error']}"
        
        return response
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error checking job status: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to check job status: {str(e)}"
        )
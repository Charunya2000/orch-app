# import cx_Oracle
# import os
# import json


# import asyncio
# from datetime import datetime, date
# from typing import Optional
# from pydantic import BaseModel



# from fastapi import APIRouter
# from app.config import Config

# global_config = Config()
# oracle_router = APIRouter()


# # Oracle client initialization for both local and Docker environments
# try:
#     # Check if running in Docker container
#     if os.path.exists('/opt/oracle/instantclient'):
#         # Docker environment
#         instant_client_path = '/opt/oracle/instantclient'
#     else:
#         # Local Mac environment
#         instant_client_path = os.path.expanduser("~/oracle/instantclient-basic-macos.arm64-23.3.0.23.09-2")
    
#     print(f"Initializing Oracle client from: {instant_client_path}")
    
#     # Only initialize if the path exists
#     if os.path.exists(instant_client_path):
#         cx_Oracle.init_oracle_client(lib_dir=instant_client_path)
#         print("Oracle client initialized successfully")
#     else:
#         print(f"Warning: Oracle client path not found: {instant_client_path}")
#         print("Assuming Oracle client is already initialized in the environment")
        
# except Exception as e:
#     print(f"Error initializing Oracle Client: {e}")
#     print("Continuing without explicit Oracle client initialization")



# # Connection parameters
# username = global_config.ORACLE_DB_USERNAME 

# password = global_config.ORACLE_DB_PASSWORD 
# host =  global_config.ORACLE_DB_HOST 
# port = global_config.ORACLE_DB_PORT 
# service_name = global_config.ORACLE_DB_SERVICENAME 

# dsn = cx_Oracle.makedsn(host, port, service_name=service_name)


# # JSON serializer to handle Oracle types like DATE
# def json_serializer(obj):
#     if isinstance(obj, (date, datetime)):
#         return obj.isoformat()
#     raise TypeError(f"Type {type(obj)} not serializable")

# # Connect to the database
# def get_person_info(person_id):
#     connection = None
#     result = []
#     try:
#         connection = cx_Oracle.connect(username, password, dsn)
#         cursor = connection.cursor()
        
#         # Execute SQL query
#         sql_query = """
#         WITH PERSON AS (
#             SELECT
#                 PERSON_ID,
#                 FULL_NAME,
#                 BIRTH_DATE
#             FROM MEMBER_OWNER.TAP_PERSON
#         ) Select * from PERSON
#         WHERE PERSON_ID = :id
#         """
        
#         cursor.execute(sql_query, id=person_id)
        
#         # Get column names
#         columns = [col[0] for col in cursor.description]
        
#         # Fetch all rows as dictionaries
#         for row in cursor:
#             # Convert row to dictionary with column names as keys
#             row_dict = dict(zip(columns, row))
#             result.append(row_dict)
        
#         # Convert the result to JSON string
#         json_result = json.dumps(result, default=json_serializer)
#         return json_result
            
#     except cx_Oracle.Error as error:
#         print(f"Database error: {error}")
#         return json.dumps({"error": str(error)})
#     finally:
#         # Close the connection
#         if connection:
#             connection.close()
#             print("Database connection closed")


# def get_eligibility_info(mrn_number, region_code):
#     """
#     Retrieve detailed eligibility information for a person using MRN number and region code.
    
#     Args:
#         mrn_number (str): Medical Record Number of the person
#         region_code (str): Region code for the person (e.g., 'NCR')
    
#     Returns:
#         str: JSON string containing eligibility information or error message
#     """
#     connection = None
#     result = []
#     try:
#         connection = cx_Oracle.connect(username, password, dsn)
#         cursor = connection.cursor()
        
#         # Execute SQL query with comprehensive eligibility information
#         sql_query = """
#         WITH PERSON AS (
#             SELECT 
#                 PERSON_ID,
#                 FULL_NAME,
#                 BIRTH_DATE
#             FROM MEMBER_OWNER.TAP_PERSON
#         ),

#         PERSON_COV AS (
#             SELECT 
#                 TPC.PERSON_ID,
#                 TPC.COVERAGE_ID,
#                 TPC.EFFECTIVE_START_DATE,
#                 TPC.REGION_CODE,
#                 TPC.MRN_NUMBER,  -- Corrected from MRN_N.MBER
#                 TPC.PERSON_ENROLL_REASON_CODE,
#                 TPC.PERSON_TERM_REASON_CODE,
#                 TPC.EFFECTIVE_END_DATE,
#                 TPC.GROUP_MEMBER_ID
#             FROM MEMBER_OWNER.TAP_PERSON_COVERAGE TPC
#             WHERE TPC.REGION_CODE IS NOT NULL
#         ),

#         COVERAGE AS (
#             SELECT 
#                 COVERAGE_ID,
#                 PLAN_GROUP_ID,
#                 COMMUNITY_ID,
#                 CONTACT_DATE,
#                 SUBSCRIBER_ID,
#                 SUBSCRIBER_NAME,
#                 SUBSCRIBER_SEX_CODE,
#                 SUBSCRIBER_SSN,
#                 SUBSCRIBER_HOME_PHONE,
#                 COVERAGE_START_DATE,
#                 COVERAGE_END_DATE,
#                 COVERAGE_ENROLL_REASON_CODE,
#                 COVERAGE_EFFECTIVE_DATE_CHANGE_REASON_CODE,
#                 COVERAGE_TERM_REASON_CODE,
#                 COVERAGE_TYPE_CODE,
#                 COVERAGE_STATUS_CODE,
#                 GROUP_SUBSCRIBER_ID
#             FROM MEMBER_OWNER.TAP_COVERAGE
#         ),

#         PLAN_GROUP AS (
#             SELECT 
#                 PLAN_GROUP_ID,
#                 NATIONAL_CUSTOMER_ID,
#                 REGIONAL_CUSTOMER_ID,
#                 ELIGIBILITY_SUBGROUP_ID,
#                 TERM_REASON_CODE,
#                 PLAN_GROUP_NAME
#             FROM MEMBER_OWNER.TAP_PLAN_GROUP
#         ),

#         PREMIUM AS (
#             SELECT *
#             FROM (
#                 SELECT 
#                     COVERAGE_ID,
#                     EFFECTIVE_START_DATE,
#                     PERSON_ID,
#                     PREMIUM_RATE,
#                     ROW_NUMBER() OVER (
#                         PARTITION BY COVERAGE_ID
#                         ORDER BY EFFECTIVE_START_DATE DESC
#                     ) AS RN
#                 FROM MEMBER_OWNER.TAP_PERSON_COVERAGE_PREMIUM_RATE
#             )
#             WHERE RN = 1
#         )

#         SELECT DISTINCT 
#             P.PERSON_ID,
#             TPM.ID_VALUE AS MRN_NUMBER,
#             TPM.REGION_CODE,
#             P.FULL_NAME,
#             P.BIRTH_DATE,
#             PC.COVERAGE_ID,
#             COV.COVERAGE_START_DATE,
#             COV.COVERAGE_END_DATE,
#             PC.GROUP_MEMBER_ID,
#             COV.PLAN_GROUP_ID,
#             COV.SUBSCRIBER_ID,
#             COV.COVERAGE_ENROLL_REASON_CODE,
#             COV.COVERAGE_EFFECTIVE_DATE_CHANGE_REASON_CODE,
#             COV.COVERAGE_TERM_REASON_CODE,
#             COV.COVERAGE_TYPE_CODE,
#             COV.COVERAGE_STATUS_CODE,
#             PG.NATIONAL_CUSTOMER_ID,
#             PG.REGIONAL_CUSTOMER_ID,
#             PG.ELIGIBILITY_SUBGROUP_ID,
#             PG.PLAN_GROUP_NAME,
#             PRE.PREMIUM_RATE
#         FROM PERSON P
#         INNER JOIN PERSON_COV PC ON PC.PERSON_ID = P.PERSON_ID
#         INNER JOIN COVERAGE COV ON PC.COVERAGE_ID = COV.COVERAGE_ID
#         INNER JOIN PLAN_GROUP PG ON PG.PLAN_GROUP_ID = COV.PLAN_GROUP_ID
#         LEFT JOIN PREMIUM PRE ON PRE.COVERAGE_ID = PC.COVERAGE_ID
#         INNER JOIN MEMBER_OWNER.TAP_PERSON_MRN TPM ON P.PERSON_ID = TPM.PERSON_ID
#         WHERE TPM.ID_VALUE = :mrn AND TPM.REGION_CODE = :region
#         """
        
#         # Execute the query with bind variables
#         cursor.execute(sql_query, mrn=mrn_number, region=region_code)
        
#         # Get column names
#         columns = [col[0] for col in cursor.description]
        
#         # Fetch all rows as dictionaries
#         for row in cursor:
#             # Convert row to dictionary with column names as keys
#             row_dict = dict(zip(columns, row))
#             result.append(row_dict)
        
#         # Handle empty result
#         if not result:
#             return json.dumps({"message": f"No eligibility information found for MRN {mrn_number} in region {region_code}."})
            
#         # Convert the result to JSON string
#         return json.dumps(result, default=json_serializer)
            
#     except cx_Oracle.Error as error:
#         print(f"Database error: {error}")
#         return json.dumps({"error": str(error)})
#     except Exception as e:
#         print(f"Unexpected error: {e}")
#         return json.dumps({"error": str(e)})
#     finally:
#         # Close the connection
#         if connection:
#             connection.close()
#             print("Database connection closed")



# class PersonRequest(BaseModel):
#     person_id: str

# class PersonResponse(BaseModel):
#     response: Optional[str] = None


# class EligibilityRequest(BaseModel):
#     mrn_number: str
#     region_code: str

# class EligibilityResponse(BaseModel):
#     response: Optional[str] = None


# @oracle_router.post("/eligibility-info", response_model=EligibilityResponse)
# async def get_eligibility_details(request: EligibilityRequest) -> EligibilityResponse:
#     """
#     Retrieve person information from Oracle database by ID
#     """
#     resp = PersonResponse()
    
#     try:
#         # Call the synchronous database function
#         # We use asyncio.to_thread to avoid blocking the event loop
#         result = await asyncio.to_thread(get_eligibility_info, request.mrn_number, request.region_code)
#         resp.response = result
#     except Exception as e:
#         error_message = f"Error retrieving eligibility information: {str(e)}"
#         print(error_message)
#         resp.response = json.dumps({"error": error_message})
    
#     return resp



# @oracle_router.post("/person-info", response_model=PersonResponse)
# async def get_person_details(request: PersonRequest) -> PersonResponse:
#     """
#     Retrieve person information from Oracle database by ID
#     """
#     resp = PersonResponse()
    
#     try:
#         # Call the synchronous database function
#         # We use asyncio.to_thread to avoid blocking the event loop
#         result = await asyncio.to_thread(get_person_info, request.person_id)
#         resp.response = result
#     except Exception as e:
#         error_message = f"Error retrieving person information: {str(e)}"
#         print(error_message)
#         resp.response = json.dumps({"error": error_message})
    
#     return resp

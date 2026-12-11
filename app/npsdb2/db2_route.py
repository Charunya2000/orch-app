##added for NPS IBM DB2

import os
import sys
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
import logging
from app.config import Config

try:
#Check for IBM DB clidriver path and load them
    for path in sys.path:
        dll_path = os.path.join(path, "clidriver\\bin")
        if os.path.exists(dll_path):
            os.add_dll_directory(dll_path)
            logging.info("IBM DB client initialized successfully")
            break
except Exception as e:
     logging.info(f"Error initializing IBM DB Clidriver {e}")
     logging.info("Continuing without explicit IBM DB clidriver initialization")

try:
    import ibm_db
except ImportError as e:
    logging.info(f"ibm DB module not found: {e}")
    logging.info("Please ensure that the ibm db package is installed.")


# Initialize router and config
db2_router = APIRouter()
global_config = Config()


# Define the expected request body for Postman
class DB2Request(BaseModel):
    sql_query: str
    # You can add a list for params here later if needed

@db2_router.post("/query")
async def execute_db2_query(request: DB2Request):
    """
    FastAPI endpoint to execute a query against IBM DB2.
    """
    # Hardcoded test password matching your Node.js script. 
    # (Recommendation: Move this to your config or .env later!)
    #test_pwd = ""
    
    # Building the connection string exactly like the template literal in JS
    # conn_str = (
    #     f"DATABASE={global_config.DB2_DATABASE};"
    #     f"HOSTNAME={global_config.DB2_HOSTNAME};"
    #     f"PORT={global_config.DB2_PORT};"
    #     f"PROTOCOL={global_config.DB2_PROTOCOL};"
    #     f"UID={global_config.DB2_UID};"
    #     f"PWD={test_pwd};"
    # )
    HOST = global_config.NPSDB2_HOSTNAME  # Fill in your host
    PORT = global_config.NPSDB2_PORT
    DB = global_config.NPSDB2_DATABASE     # Fill in your database name
    UID = global_config.NPSDB2_ID
    PWD =global_config.NPSDB2_SECRET
   
# Constructing the connection string using f-strings correctly
    conn_str = (
        f"DATABASE={DB};"
        f"HOSTNAME={HOST};"
        f"PORT={PORT};"
        f"PROTOCOL=TCPIP;"
        f"UID={UID};"
        f"PWD={PWD};"
    )

    try:
        logging.info("Attempting to connect to DB2...")
        # Open connection
        conn = ibm_db.connect(conn_str, "", "")
        
        # Execute the query
        logging.info(f"Executing query: {request.sql_query}")
        stmt = ibm_db.exec_immediate(conn, request.sql_query)
        
        # Fetch the results into a list of dictionaries (JSON friendly)
        result_data = []
        dictionary = ibm_db.fetch_assoc(stmt)
        while dictionary != False:
            result_data.append(dictionary)
            dictionary = ibm_db.fetch_assoc(stmt)
            
        # Ensure connection is closed 
        ibm_db.close(conn)
        
        return {
            "success": True, 
            "data": result_data
        }

    except Exception as e:
        logging.error(f"DB2 Query failed: {str(e)}")
        # If connection is open, try to close it on error
        try:
            ibm_db.close(conn)
        except:
            pass
        
        raise HTTPException(status_code=500, detail=str(e))
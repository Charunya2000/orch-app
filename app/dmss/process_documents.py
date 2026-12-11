import asyncio
import json
import os
import io
from app.dmss.process_excel import process_excel
from app.dmss.index import creat_index, run_index, index_exists, run_docx_index, creat_docx_index, creat_metadata_index, run_metadata_index
from app.dmss.rag_workflow import extract_docx_metadata
from docx import Document as DocxDocument

from typing import List
from fastapi import APIRouter, Header, UploadFile, File, Form


excel_api = APIRouter()

from app.dmss.schema import RequirementResponse



@excel_api.post("/indexer", response_model=RequirementResponse)
async def excel_endpoint(query: str = Form(...), 
                         letters: List[UploadFile] = File([]), 
                         test_case_templates: List[UploadFile] = File([]),
                         assignment_sheets: List[UploadFile] = File([]),
                         uploaded_notes: List[UploadFile] = File([]),
                         authorization: str = Header(None)):
    query_data = json.loads(query)
    
    resp = RequirementResponse()

    smartnote_id = query_data.get('smartnote_id', '')

    if letters:
        for file in letters:
            file_name = file.filename
            file_name_, file_ext = os.path.splitext(file_name.lower())
            data = await file.read()
            document_type = "letter"
            if file_ext == '.docx':
                print("Processing ", file_name)

                # ── existing: index text chunks ───────────────────────────
                if not index_exists("dmss_001"):
                    print(f"Creating docx index for {file_name}...")
                    creat_docx_index()
                
                run_docx_index(io.BytesIO(data), file_name, document_type, smartnote_id)

                # ── NEW: extract and index metadata ───────────────────────
                if not index_exists("dmss_metadata"):
                    print(f"Creating metadata index...")
                    creat_metadata_index()

                print(f"Extracting metadata for {file_name}...")
                docx_file = DocxDocument(io.BytesIO(data))                          # parse docx from bytes
                metadata = await asyncio.to_thread(                                 # LibreOffice render must not block the event loop
                    extract_docx_metadata,
                    docx_file=docx_file,
                    document_name=file_name,
                    smartnote_id=smartnote_id,
                    document_type=document_type,
                    docx_bytes=data,
                )
                run_metadata_index(file_name, document_type, smartnote_id, metadata) # store in index
                print(f"Metadata indexed for {file_name}")

    if uploaded_notes:
        for file in uploaded_notes:
            file_name = file.filename
            file_name_, file_ext = os.path.splitext(file_name.lower())
            data = await file.read()
            document_type = "uploaded_notes"
            if file_ext == '.docx':
                print("Processing ", file_name)

                if not index_exists("dmss_001"):
                    print(f"Creating docx index for {file_name}...")
                    creat_docx_index()
                
                run_docx_index(io.BytesIO(data), file_name, document_type, smartnote_id)


    if test_case_templates:
        for file in test_case_templates:
            file_name = file.filename
            file_name_, file_ext = os.path.splitext(file_name.lower())
            data = await file.read()
            document_type = "test_case_template"
            if file_ext == '.xlsx':
                print("Processing ", file_name)
                content = process_excel(io.BytesIO(data), file_name, document_type, smartnote_id)

                if not index_exists("excel_idx"):
                    print(f"Creating excel index for {file_name}...")
                    creat_index()
                
                run_index(content)


    if assignment_sheets:
        for file in assignment_sheets:
            file_name = file.filename
            file_name_, file_ext = os.path.splitext(file_name.lower())
            data = await file.read()
            document_type = "assignment_sheet"
            if file_ext == '.xlsx':
                print("Processing ", file_name)
                content = process_excel(io.BytesIO(data), file_name, document_type, smartnote_id)

                if not index_exists("excel_idx"):
                    print(f"Creating excel index for {file_name}...")
                    creat_index()
                
                run_index(content)


            # file_name = file.filename
            # file_name_, file_ext = os.path.splitext(file_name.lower())
            # data = await file.read()
            # document_type = "assignment_sheet" if "assignment" in file_name_.lower() else "test_case_template"


            # if file_ext == '.xlsx':
            #     print("Processing ", file_name)
            #     content = process_excel(io.BytesIO(data), file_name, document_type, smartnote_id)

            #     if not index_exists("excel_idx"):
            #         print("Creating excel index for ...")
            #         creat_index()
                
            #     run_index(content)
            
            # if file_ext == '.docx':
            #     print("Processing ", file_name)

            #     if not index_exists("dmss_001"):
            #         print("Creating docx index...")
            #         creat_docx_index()
                
            #     run_docx_index(io.BytesIO(data), file_name, document_type, smartnote_id)

                # del_ind = True
                # if del_ind == True:
                #     del_index()

    resp.response = f"Uploaded documents have been processed and indexed!"

    return resp

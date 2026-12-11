import json
import time
import logging
import sys
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from typing import List, Optional, Literal
from app.dmss.rag_workflow import rag_azure_pipeline_async, rag_azure_pipeline


class Message(BaseModel):
    role: Literal["assistant", "user", "system"]
    content: str

class SmartnoteData(BaseModel):
    smartnote_id: str

logger = logging.getLogger("dmss_rag_router")
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    handler.setFormatter(formatter)
    logger.addHandler(handler)


class RAGWorkflowRequest(BaseModel):
    smartnote_id: SmartnoteData
    letters: List[str] = Field(default_factory=list)
    test_case_templates: List[str] = Field(default_factory=list)
    uploaded_notes: List[str] = Field(default_factory=list)
    messages: List[Message] = Field(default_factory=list)

    affects_versions: str
    # components: str
    test_case_components: List[dict]
    test_cases_names: List[str] = Field(default_factory=list)
    created_by: str
    epic_number: str
    planned_executed_date: str
    requirement_id: str
    test_case_phase: str
    # test_case_priority: str
    test_case_status: str
    test_case_type: str
    is_workflow: bool = True


class RAGQueryResponse(BaseModel):
    response: dict

rag_workflow_api = APIRouter()

@rag_workflow_api.post("/rag_workflow", response_model=RAGQueryResponse)
async def query_rag_workflow_endpoint(request: RAGWorkflowRequest):
    start_time = time.time()
    logger.info(
        f"\n{'='*70}\n[ROUTER] Incoming /rag_workflow request: smartnote_id='{request.smartnote_id.smartnote_id}', "
        f"letters={request.letters}, templates={request.test_case_templates}\n{'='*70}"
    )
    try:
        result = await rag_azure_pipeline_async(
            smartnote_id=request.smartnote_id.smartnote_id,
            letters_names=request.letters,
            test_case_template_names=request.test_case_templates,
            uploaded_notes=request.uploaded_notes,
            messages=request.messages,
            affects_versions=request.affects_versions,
            test_case_components=request.test_case_components,
            created_by=request.created_by,
            epic_number=request.epic_number,
            planned_executed_date=request.planned_executed_date,
            requirement_id=request.requirement_id,
            test_cases_names=request.test_cases_names,
            test_case_phase=request.test_case_phase,
            test_case_status=request.test_case_status,
            test_case_type=request.test_case_type,
            is_workflow=request.is_workflow
        )

        total_elapsed = time.time() - start_time
        logger.info(
            f"\n{'='*70}\n[ROUTER] /rag_workflow request completed successfully in {total_elapsed:.2f}s\n{'='*70}\n"
        )

        # Handle response wrapping
        if isinstance(result, dict):
            return RAGQueryResponse(response=result)
        else:
            return RAGQueryResponse(response="Unknown response format.")

    except Exception as e:
        total_elapsed = time.time() - start_time
        logger.exception(f"[ROUTER] Exception in RAG workflow after {total_elapsed:.2f}s: {e}")
        raise HTTPException(status_code=500, detail=f"RAG workflow pipeline failed: {str(e)}")

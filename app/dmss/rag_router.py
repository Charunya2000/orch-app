from fastapi import APIRouter, HTTPException

from pydantic import BaseModel, Field
from typing import List, Optional, Literal


from app.dmss.rag import rag_azure_pipeline

class QueryData(BaseModel):
    query: str = ""
    filter: Optional[str] = None

class SmartnoteData(BaseModel):
    smartnote_id: str = ""

class Message(BaseModel):
    role: Literal["assistant", "user", "system"]
    content: str

class RAGRequest(BaseModel):
    query: QueryData
    smartnote_id: SmartnoteData
    assignment_sheet: List[str] = Field(default_factory=list)
    letters: List[str] = Field(default_factory=list)
    test_case_templates: List[str] = Field(default_factory=list)
    saved_notes: List[str] = Field(default_factory=list)
    saved_responses: List[str] = Field(default_factory=list)
    uploaded_notes: List[str] = Field(default_factory=list)
    messages: List[Message] = Field(default_factory=list)
    assignment_sheet_exists: bool = True
    letters_exists: bool = True
    test_case_templates_exists: bool = True


class RAGQueryResponse(BaseModel):
    response: str


rag_api = APIRouter()


@rag_api.post("/rag", response_model=RAGQueryResponse)
async def query_rag_endpoint(request: RAGRequest):
    try:
        # Extract data
        query_text = request.query.query
        smartnote_id_text = request.smartnote_id.smartnote_id

        # Pass all the data to rag pipeline
        answer = await rag_azure_pipeline(
            question=query_text,
            smartnote_id=smartnote_id_text,
            assignment_sheet_names=request.assignment_sheet or "",
            letters_names=request.letters,
            uploaded_notes=request.uploaded_notes or "",
            test_case_template_names=request.test_case_templates,
            messages=request.messages
        )

        return {"response": answer.content}
    
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"RAG workflow pipeline failed: {str(e)}")
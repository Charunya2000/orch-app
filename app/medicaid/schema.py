from typing import List, Dict, Optional
from pydantic import BaseModel

#  Schemas for requirements router
class RequirementRequest(BaseModel):
    query: str
    nuid: str
    filter: str
    doc_upload: Optional[dict] = None


class RequirementResponse(BaseModel):
    response: Optional[str] = None

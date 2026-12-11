from typing import Optional
from pydantic import BaseModel


class RequirementResponse(BaseModel):
    response: Optional[str] = None

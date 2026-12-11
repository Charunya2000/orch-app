# schemas.py

from pydantic import BaseModel
from langgraph.graph import  MessagesState


class UserCreate(BaseModel):
    username: str
    password: str
    role: str


class UserLogin(BaseModel):
    username: str
    password: str


class DeleteUserRequest(BaseModel):
    username: str


class PromptQuery(BaseModel):
    prompt: str
import json
import os
import io
from typing import List, Optional, TypedDict, Union
from fastapi import APIRouter, Header, UploadFile, File, Form
from app.config import Config
from langchain_core.runnables.config import RunnableConfig
from langchain.schema import (
    BaseMessage,
    HumanMessage,
    AIMessage,
    SystemMessage
)
from langgraph.graph import StateGraph, START, END
from langchain.prompts import PromptTemplate
from langchain.chains.llm import LLMChain
from langchain_openai import AzureChatOpenAI

from datetime import date
from langchain_openai import AzureChatOpenAI
from langchain.prompts import PromptTemplate

from app.medicaid.medicaid_utils import (
    save_to_blob, 
    load_from_blob,
    extract_pdf_content,
    extract_docx,
    get_document_content,
    count_tokens,
    truncate_prompt
)

from app.config import Config

global_config = Config()
summarize_router = APIRouter()

from app.medicaid.schema import RequirementRequest, RequirementResponse


llm = AzureChatOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
    deployment_name=global_config.DEPLOYMENT_NAME_GEN,
    openai_api_type="azure",
    temperature=0.3,
    max_tokens=None,
    timeout=None,
)

user_intent_template = """
User Query: {query}
Previous Response: {previous_response}

You are an intent classifier. 

Return 1 if the user asks to generate a summary or memorandum.
Return 2 if user asks a follow up question or to summarize the previous response.
Return 3 if the user asks a generic question.
"""

followup_prompt = """
    - **Previous Response:** {previous_response}  
    - **User Query:** {query}  

    You are responding to a follow-up question on the previous response.

    This applies when 
    - The user refers to a topic, concept, term, item, section or row in the previous response. 
     **Answer:**
    """

generic_template = """
        You are responding to a generic or vague query.

        Generic queries can be about:
        - general Medicare or MediCAL topics
        - previous response
        - general topic, unrelated to Medicare or MediCAL

        "User query": {query}
        "Previous response": {previous_response}
        "context": {content}      
    """
summarize_prompt = """
        Document: {doc}


        Create a summary with the following structure:
        Memorandum 
        TO:	  leave blank \n      
        COPY: leave blank\n
        FROM: leave bank \n
        DATE: {date} 
        SUBJECT: Document name | title
        
        SUMMARY: A 100-200 words brief summary of the document
        Policy: A 400-600 words information about the policy. If there is no information on policy then leave blank
        Deliverables: Any information regarding deliverables. If there is no information on deliverables then leave blank
        Make sure all the important information from the individual summaries is preserved.

        Display output in rich text format.
     """


detect_doc_name_template = """
Extract file name from the following: {query}
"""

match_doc_name_template = """
kb_docs = {kb_docs}
input_doc = {doc}
Extract file name from kb_docs that matches with input_doc. 

Return filename string only. Do not include extra text, characters, symbols.
"""


class ComplexState(TypedDict, total=False):
    count: int
    messages: List[Union[HumanMessage, AIMessage]]  
    upload_doc: Optional[str] = ""
    intent: int = None
    previous_response: str = ""
    kb_doc_name: Optional[str] = ""

def detect_document_name(query) -> str:
    prompt = PromptTemplate(template=detect_doc_name_template, input_variables=["query"])
    chain = LLMChain(llm=llm, prompt=prompt)
    response = chain.invoke({"query": query})
    return response['text'].strip()


def save_memory(state: ComplexState, config: RunnableConfig) -> None:
    """
    Save the current 'previous_response' to Azure Blob Storage.
    """
    previous_response = state.get("previous_response", "")
    if previous_response:
        user_id = config['configurable']['user_id']
        save_to_blob(user_id, previous_response, blob_prefix='history')
        print(f"Previous response saved to blob for user {user_id}")
    

def load_memory(state: ComplexState, config: RunnableConfig) -> ComplexState:
    """
    Load 'previous_response' from Azure Blob Storage.
    """
    user_id = config['configurable']['user_id']
    previous_response = ""
    
    previous_response = load_from_blob(user_id, blob_prefix='history')
    if count_tokens(previous_response) > 4000:
        previous_response = truncate_prompt(previous_response, max_tokens=4000)
    print(f"Loaded Previous Response from Blob for user {user_id}")
    
    state["previous_response"] = previous_response
    return state


def user_intent(state: ComplexState) -> int:
    user_query = state["messages"][0].content
    previous_response = state.get("previous_response", "")
    prompt = PromptTemplate(template=user_intent_template, input_variables=["query", "previous_response"])
    chain = LLMChain(llm=llm, prompt=prompt)
    response = chain.invoke({"query": user_query, "previous_response": previous_response})
    ai_message = response["text"].strip()
    try:
        intent = int(ai_message)  # Convert extracted text to integer
        if intent not in [1, 2, 3]:  
            intent = None 
    except ValueError:
        intent = None
        print("Value Error: User intent not recognized")

    print(intent)

    state["intent"] = intent

    return state

def summarize(state: ComplexState) -> ComplexState:
    user_intent = state.get("intent", None)
    if user_intent==1:
        user_query = state["messages"][0].content
        uploaded_document = state.get("upload_doc", None)
        links_ = ""

        if uploaded_document is None:
            filename = detect_document_name(user_query)
            docs, links = get_document_content(user_query, filename)
            for link in links:
                links_ += link + "\n"
            docs_ = docs + "\n\n Reference Documents Links: \n" + links_
            context_token_limit = 128000 - 1
            if count_tokens(docs_) > context_token_limit:
                docs_ = truncate_prompt(docs_, max_tokens=context_token_limit)
        else:
            docs_ = uploaded_document
        today=date.today()
        prompt = PromptTemplate(template=summarize_prompt, input_variables=["doc", "date"]) 
        chain = LLMChain(llm=llm, prompt=prompt)
        response = chain.invoke({"doc": docs_, "date": today}) 
        new_message = AIMessage(content=response["text"].strip()) 
        state["previous_response"] = response["text"].strip() 
        
        state["messages"].append(new_message)
        state["count"] += 1  

    return state


def follow_up(state: ComplexState) -> ComplexState:
    user_intent = state.get('intent',None)
    if user_intent==2:
        user_query = state["messages"][0].content
        previous_response = state.get('previous_response', None)
        try:
            prompt = PromptTemplate(template=followup_prompt, input_variables=["previous_response", "query"]) 
            chain = LLMChain(llm=llm, prompt=prompt)
            response = chain.invoke({"previous_response": previous_response, "query": user_query}) 
            new_message = AIMessage(content=response["text"].strip()) 
            state["previous_response"] = response["text"].strip() 
        except:
            new_message = "Sorry, something went wrong. Please contact admin."
        state["messages"].append(new_message)
        state["count"] += 1  

    return state


def generic(state: ComplexState) -> ComplexState:
    user_intent = state.get('intent',None)
    if user_intent==3:
        user_query = state["messages"][0].content
        previous_response = state.get('previous_response', None)
        uploaded_document = state.get('upload_doc', None)
        doc_content = ""
        links_ = ""
        if uploaded_document is None:
            filename = detect_document_name(user_query)
            docs, links = get_document_content(user_query, filename)
            for link in links:
                links_ += link + "\n"
            docs_ = docs + "\n\n Reference Documents Links: \n" + links_
            context_token_limit = 128000 - 1
            if count_tokens(docs_) > context_token_limit:
                doc_content = truncate_prompt(docs_, max_tokens=context_token_limit)
        else:
            doc_content = uploaded_document
        try:
            prompt = PromptTemplate(template=generic_template, input_variables=["content", "previous_response", "query"]) 
            chain = LLMChain(llm=llm, prompt=prompt)
            try:
                response = chain.invoke({"content": doc_content, "previous_response": previous_response, "query": user_query}) 
            except:
                print("No response")
            new_message = AIMessage(content=response["text"].strip()) 
            state["previous_response"] = response["text"].strip()
        except:
            new_message = "Sorry, something went wrong. Please contact admin."
        state["messages"].append(new_message)
        state["count"] += 1

    return state
    


workflow = StateGraph(ComplexState)

workflow.add_node("determine_intent", user_intent)
workflow.add_node("load_from_memory", load_memory)
workflow.add_node("summarize", summarize)
workflow.add_node("follow_up", follow_up)
workflow.add_node("generic", generic)
workflow.add_node("save_to_memory", save_memory)

workflow.add_edge(START, "load_from_memory")  
workflow.add_edge("load_from_memory", "determine_intent")
workflow.add_edge("determine_intent", "summarize") 
workflow.add_edge("summarize", "follow_up")
workflow.add_edge("follow_up", "generic") 
workflow.add_edge("generic", "save_to_memory")
workflow.add_edge("save_to_memory", END)  

agent = workflow.compile()

@summarize_router.post("/summarize", response_model=RequirementResponse)
async def summarize_(query: str = Form(...), files: List[UploadFile] = File([]), authorization: str = Header(None)):
    resp = RequirementResponse()
    try:
        query_data = json.loads(query)
        user_id = query_data.get('nuid', '')
        config = {
                "configurable": {
                "user_id": user_id
            }
        }
        doc_content = ""
        if files:
                for file in files:
                    file_name = file.filename
                    file_name_, file_ext = os.path.splitext(file_name)
                    req_data = await file.read()
                    if file_ext == '.pdf':
                        text = extract_pdf_content(io.BytesIO(req_data))
                        doc_content = f"Document: {file_name}\n{text}\n"
                    elif file_ext == '.docx':
                        text = extract_docx(io.BytesIO(req_data))
                        doc_content = f"Document: {file_name}\n{text}\n"

                    input_msgs = {"count": 1, 
                            "messages": [HumanMessage(content=query_data.get('query', ''))],
                            "upload_doc": doc_content
                            }
                    break
        else:
            input_msgs = {"count": 1, 
                        "messages": [HumanMessage(content=query_data.get('query', ''))]
                        }
        
        result = agent.invoke(input_msgs, config)

        final_msg = result["messages"][-1]

        if isinstance(final_msg, AIMessage):
            resp.response = final_msg.content
        else:
            resp.response = "No AI response."

        return resp
    
    except Exception as e:
        resp.response = f"Sorry, something went wrong. Please contact admin."

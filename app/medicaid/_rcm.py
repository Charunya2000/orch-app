import os
import io
import json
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
import pymupdf4llm

rcm_router = APIRouter()
global_config = Config()


from app.medicaid.medicaid_utils import (
    extract_docx,
    extract_pdf_content,
    save_to_blob, 
    load_from_blob,
    truncate_prompt,
    count_tokens
)

from app.medicaid.schema import RequirementRequest, RequirementResponse

user_intent_template = """
        User query:{query}
        Original Response: {original_response}
        Previous Response: {previous_response}

        Role:
        You are an intent classifier agent. 
        Your task is to determine, based on "User query", whether the user wants to:
        1. transfer or organize document. 
        2. follow-up on previous response.
        3. ask generic question.
        4. follow-up on the original response.
        5. modify the table.

        Classification Criteria:
        Return 1 if the user asks to transfer or organize document.
        Return 2 if the user asks follow-up question on previous response.
        Return 3 if the user asks a generic question.
        Return 4 if the user asks a follow-question on the original response.
        Return 5 if the user modify or make changes to the table.

        Respond with exactly one digit: 1, 2, 3, 4, 5 (no extra text, explanations, or symbols).
    """

organize_content_template = """
    Document (Markdown): {doc}

    Role:

    Parse through the provided Document, extract the following information and present it in a table format:

    RCM Document ID: This should be the document name.
    Subject: This should be the SUBJECT of the document.
    Section Title: This should be the section heading. 
    Summary: Summary of the section.
    Section Details: This should be the verbatim content extracted from document for each section.
    
    Instructions:

    If the content length under a heading is less than 300 words, place the entire content in a single section.
    If the content length exceeds 300 words, split the content into multiple sections. Each section should contain approximately 300 words. Dynamically generate section titles for the split sections, based on the original heading and a brief description of the content.
    Do not include the following in the output: Document Date, Recipient or Sender details, addresses, contact information, or signatures. If a section contains any of these details, do not include that section in the output table.
    The summary of the section should be a brief summary of the corresponding section details.
    If the required information cannot be determined or if any part is unclear, ask clarifying questions instead of making assumptions.

"""


followup_prompt = """
    **Previous Response:** {previous_response}
    **Optional Document Context:** {context}  
    **User Query:** {query}  

    You are responding to a follow-up question on the previous response.
    
    **Answer:**
    """

followup_prompt_ = """
    **Original Response / Table:** {original_response}
    **User Query:** {query}  

    You are responding to a follow-up question on the original response or table.

    **Answer:**
    """

generic_template = """
        "User query": {query}
        "Previous response": {previous_response}
        "context": {content}

        If user query is generic, vague, or unrelated to the topic of MediCAL, Medicare, regulatory requirements or compliance, respond using your foundational knowledge.
        Otherwise, use provided context and previous response as your knowledge. 

        Provide links to the reference documentation at the end of the response.
        
    """

modify_table = """
    **Original Response / Table:** {original_response}  
    **User Query:** {query}  

    Your task is to modify the original response. 
    Regenerate the table in original response as per user query.
    Display output as a table

    
    **Answer:**
    """


llm = AzureChatOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
    deployment_name=global_config.DEPLOYMENT_NAME_GEN,
    openai_api_type="azure",
    temperature=0.3
)

class ComplexState(TypedDict, total=False):
    count: int
    messages: List[Union[HumanMessage, AIMessage]]  
    upload_doc: Optional[str] = ""
    intent: int = 1
    previous_response: Optional[str]
    base_response: Optional[str]

    
def save_memory(state: ComplexState, config: RunnableConfig) -> None:
    """
    Save the current 'previous_response' to Azure Blob Storage.
    """
    base_response = state.get("base_response", "")
    if base_response!="":
        user_id = config['configurable']['user_id']
        save_to_blob(user_id, base_response, blob_prefix="base_history")
        print(f"Base response saved to blob for user {user_id}")

    previous_response = state.get("previous_response", "")
    if previous_response:
        user_id = config['configurable']['user_id']
        save_to_blob(user_id, previous_response, blob_prefix="history")
        print(f"Previous response saved to blob for user {user_id}")
    

def load_memory(state: ComplexState, config: RunnableConfig) -> ComplexState:
    """
    Load 'previous_response' from Azure Blob Storage.
    """
    user_id = config['configurable']['user_id']
    previous_response = ""
    base_response = ""
    base_response= load_from_blob(user_id, blob_prefix="base_history")
    if base_response:
        if count_tokens(base_response) > 4000:
            base_response = truncate_prompt(base_response, max_tokens=4000)
        print(f"Loaded Base Response from Blob for user {user_id}")

    previous_response = load_from_blob(user_id, blob_prefix="history")
    if previous_response:
        if count_tokens(previous_response) > 4000:
            previous_response = truncate_prompt(previous_response, max_tokens=4000)
        print(f"Loaded Previous Response from Blob for user {user_id}")
    
    state["previous_response"] = previous_response
    state["base_response"] = base_response
    return state


def user_intent(state: ComplexState) -> int:
    user_query = state["messages"][0].content
    base_response = state.get("base_response", "")
    previous_response = state.get("previous_response", "")

    prompt = PromptTemplate(template=user_intent_template, input_variables=["query", "original_response", "previous_response"])
    intent_chain = LLMChain(llm=llm, prompt=prompt)
    response = intent_chain.invoke({"query": user_query, "original_response": base_response, "previous_response": previous_response})
    ai_message = response["text"].strip()
    try:
        intent = int(ai_message)  # Convert extracted text to integer
        if intent not in [1, 2, 3, 4, 5]:  
            intent = 3 # Default to 3 
    except ValueError:
        intent = None
        print("Value Error: User intent not recognized")

    state["intent"] = intent

    return state


def follow_up(state: ComplexState) -> ComplexState:
    user_intent = state.get('intent',None)
    if user_intent==2:
        user_query = state["messages"][0].content
        previous_response = state.get('previous_response', "")
        doc_content = state.get('upload_doc', None)
        try:
            prompt = PromptTemplate(template=followup_prompt, input_variables=["previous_response", "query", "context"]) 
            chain = LLMChain(llm=llm, prompt=prompt)
            response = chain.invoke({"previous_response": previous_response, "query": user_query, "context": doc_content}) 
            new_message = AIMessage(content=response["text"].strip()) 
            state["previous_response"] = response["text"].strip() 
        except:
            new_message = "Sorry, something went wrong. Please contact admin."
        state["messages"].append(new_message)
        state["count"] += 1  

    elif user_intent == 4:
        user_query = state["messages"][0].content
        base_response = state.get('base_response', "")
        doc_content = state.get('upload_doc', None)
        try:
            prompt = PromptTemplate(template=followup_prompt_, input_variables=["original_response", "query", "context"]) 
            chain = LLMChain(llm=llm, prompt=prompt)
            response = chain.invoke({"original_response": base_response, "query": user_query, "context": doc_content}) 
            new_message = AIMessage(content=response["text"].strip()) 
            state["previous_response"] = response["text"].strip() 
        except:
            new_message = "Sorry, something went wrong. Please contact admin."
        state["messages"].append(new_message)
        state["count"] += 1  

    elif user_intent == 5:
        user_query = state["messages"][0].content
        base_response = state.get('base_response', "")
        try:
            prompt = PromptTemplate(template=modify_table, input_variables=["original_response", "query"]) 
            chain = LLMChain(llm=llm, prompt=prompt)
            response = chain.invoke({"original_response": base_response, "query": user_query}) 
            new_message = AIMessage(content=response["text"].strip()) 
            state["previous"] = response["text"].strip() 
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
        doc_content = state.get('upload_doc', None)
        try:
            prompt = PromptTemplate(template=generic_template, input_variables=["content", "previous_response", "query"]) 
            chain = LLMChain(llm=llm, prompt=prompt)
            response = chain.invoke({"content": doc_content, "previous_response": previous_response, "query": user_query}) 
            new_message = AIMessage(content=response["text"].strip()) 
            state["previous_response"] = response["text"].strip()
        except:
            new_message = "Sorry, something went wrong. Please contact admin."
        state["messages"].append(new_message)
        state["count"] += 1

    return state


def organize_content(state: ComplexState) -> ComplexState:
    user_intent = state.get('intent',None)
    print(f"User Intent: {user_intent}")
    if user_intent==1:
        try: 
            doc_content = state.get('upload_doc', None)
            prompt = PromptTemplate(template=organize_content_template, input_variables=["doc"])
            print("Invoking Chain")
            chain = LLMChain(llm=llm, prompt=prompt)
            response = chain.invoke({"doc": doc_content})
            print("Response received")
            state["base_response"] = response["text"].strip()
            new_message = AIMessage(content=response["text"].strip())  
        except:
            new_message = "I'm sorry but I could not find enough information to process your request. \n" \
            "Please provide the document so that I can extract the necessary information and present it in the requested table format.\n" \
            "If the issue persists, please contact admin."
        state["messages"].append(new_message)
        state["count"] += 1 


    return state


workflow = StateGraph(ComplexState)


workflow.add_node("determine_intent", user_intent)
workflow.add_node("load_from_memory", load_memory)
workflow.add_node("organize_content", organize_content)
workflow.add_node("follow_up", follow_up)
workflow.add_node("generic", generic)
workflow.add_node("save_to_memory", save_memory)


workflow.add_edge(START, "load_from_memory")  
workflow.add_edge("load_from_memory", "determine_intent")
workflow.add_edge("determine_intent", "organize_content")
workflow.add_edge("organize_content", "follow_up")
workflow.add_edge("follow_up", "generic")
workflow.add_edge("generic", "save_to_memory")
workflow.add_edge("save_to_memory", END)  

agent = workflow.compile()


@rcm_router.post("/rcm", response_model=RequirementResponse)
async def rcm__endpoint(query: str = Form(...), files: UploadFile = File(None), authorization: str = Header(None)):
    resp = RequirementResponse()
    try:
        import pymupdf
        query_data = json.loads(query)

        user_id = query_data.get('nuid', '')
        config = {
                "configurable": {
                "user_id": user_id
            }
        }
        md_text=""
        if files:
            file_name = files.filename
            file_name_, file_ext = os.path.splitext(file_name)
            req_data = await files.read()
            req_data = io.BytesIO(req_data)

            if file_ext == '.pdf':
                # doc = fitz.Document(stream=req_data)
                doc = pymupdf.open(stream=req_data)
                md_text = pymupdf4llm.to_markdown(doc)

            input_msgs = {"count": 1, 
                        "messages": [HumanMessage(content=query_data.get('query', ''))],
                        "upload_doc": md_text
                        }
        else:
            input_msgs = {"count": 1, 
                        "messages": [HumanMessage(content=query_data.get('query', ''))],
                        }
            # resp.response = "Please upload a file to proceed."
            
        result = agent.invoke(input_msgs, config)

        final_msg = result["messages"][-1]

        if isinstance(final_msg, AIMessage):
            resp.response = final_msg.content
        else:
            resp.response = "No AI response."
        return resp
    
    
    except Exception as e:
        resp.response = f"Sorry, I could not generate a response. Please reach out to admin for assistance."
        return resp
        

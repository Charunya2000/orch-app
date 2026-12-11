import json
import io
import os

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
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings
from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient

from app.medicaid.medicaid_utils import (
    extract_docx,
    extract_pdf_content,
    save_to_blob, 
    load_from_blob, 
    rag_search,
    count_tokens,
    truncate_prompt
)
from app.medicaid.schema import RequirementRequest, RequirementResponse


req_router = APIRouter()
global_config = Config()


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

# Embeddings model
embeddings = AzureOpenAIEmbeddings(
    model=global_config.DEPLOYMENT_NAME_EMBED,
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    openai_api_version=global_config.AZURE_OPENAI_API_VERSION, 
)

# Initialize the Azure Search client
search_client = SearchClient(
    endpoint=global_config.SEARCH_ENDPOINT,
    index_name='medicaid-001',
    credential=AzureKeyCredential(global_config.SEARCH_KEY)
)

extract_intent_template = """
        User query:{query}
        Previous Response: {previous_response}

        Role:
        You are an intent classifier agent. 

        Classification Criteria:
        Return 1 if the user intends to extract or generate regulatory requirements.
        Return 2 if the user is asking a follow-up on a previously generated response.


        Respond with exactly one digit: 1 or 2 (no extra text, explanations, or symbols).
    """

extract_template = """
    You are a regulatory compliance expert.

    **Context**: {document}

    Task: 
    Identify and extract all relevant regulatory requirements, rules, and compliance guidelines from the provided context and generate a list of regulatory requirements for the given topic.
    Each requirement should be in a concise summary of the requirement. Include any reference documents or citations along with each requirement from which it is extracted or generated.
    If the requirements are generated from an APL, provide a list of superseded APLs where applicable.
    """

search_template = """
    You are a regulatory compliance expert.

    **Context**: {context}
    **User Query: {query}

    **Task**: 
    Identify and extract all relevant regulatory requirements, rules, and compliance guidelines from the provided context and generate a list of regulatory requirements for the given topic.
    Each extracted requirement should be in a concise summary format. Include any reference documents or citations along with each requirement from which it is extracted or generated.
    If the requirements are extracted from an APL, provide a list of superseded APLs, where applicable, along with the names of APLs from which the requirements were extracted.
    Include the list of relevant "Reference Documentation" links in the response. 

    If user explicitly asks to generate requirements from latest or most recent APL, generate requirements based on the content of most recent APL and only include the link to latest APL in the repsonse. 
    Identify latest APL based on 'Date' specified within the content of that APL.
"""

followup_prompt = PromptTemplate(
    template="""
    You are responding to a follow-up question about previously generated regulatory requirements.
    - **Previous Response:** {previous_response}  
    - **Additional Context (if applicable):** {document}  
    - **User Query:** {query}  
    """,
    input_variables=["previous_response", "document", "query"]
)


class ComplexState(TypedDict, total=False):
    count: int
    messages: List[Union[HumanMessage, AIMessage]]  
    upload_doc: Optional[str] = ""
    intent: int = 1
    previous_response: str = ""
    
def save_memory(state: ComplexState, config: RunnableConfig) -> None:
    """
    Save the current 'previous_response' to Azure Blob Storage.
    """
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
    
    previous_response = load_from_blob(user_id, blob_prefix="history")
    if count_tokens(previous_response) > 4000:
        previous_response = truncate_prompt(previous_response, max_tokens=4000)
    print(f"Loaded Previous Response from Blob for user {user_id}")
    
    state["previous_response"] = previous_response
    return state



# LLM Node
def call_model(state: ComplexState) -> ComplexState:

    user_query = state["messages"][0].content
    uploaded_document = state.get("upload_doc")
    intent = state.get("intent", 1)
    print("User Intent: ", intent)
    previous_response = state.get("previous_response", "")
    
    if uploaded_document:
        document_content = uploaded_document
        if intent == 1:
            prompt = PromptTemplate(template=extract_template, input_variables=["document", "user_query"])
            chain = LLMChain(llm=llm, prompt=prompt)
            response = chain.invoke({"document": document_content, "user_query": user_query})
        elif intent == 2:
            chain = LLMChain(llm=llm, prompt=followup_prompt)
            response = chain.invoke({"previous_response": previous_response, "document": document_content, "query": user_query})
        else:
            response = {"text": "I could not determine your intent."}
        state["previous_response"] = response["text"].strip()
        
    else:
        if intent == 1:
            links_ = ""
            context,links = rag_search(user_query)
            for link in links:
                links_ += link + "\n"
            context = context + "\n\n Reference Documents Links: \n" + links_
            context_token_limit = 128000 - 1 - count_tokens(previous_response)
            if count_tokens(context) > context_token_limit:
                context = truncate_prompt(context, max_tokens=context_token_limit)
            prompt = PromptTemplate(template=search_template, input_variables=["context", "query"])
            chain = LLMChain(llm=llm, prompt=prompt)
            response = chain.invoke({"context": context, "query": user_query})
            state["previous_response"] = f"{context}\n{response['text'].strip()}"
        elif intent == 2:
            chain = LLMChain(llm=llm, prompt=followup_prompt)
            response = chain.invoke({"previous_response": previous_response, "document": None, "query": user_query})
            state["previous_response"] = response["text"].strip()
        else:
            response = {"text": "I could not determine your intent."}
        
    new_message = AIMessage(content=response["text"].strip())  
    state["messages"].append(new_message)
    state["count"] += 1  

    return state

def user_intent(state: ComplexState) -> int:
    user_query = state["messages"][0].content
    previous_response = state.get("previous_response", "")
    prompt = PromptTemplate(template=extract_intent_template, input_variables=["query", "previous_response"])
    chain = LLMChain(llm=llm, prompt=prompt)
    response = chain.invoke({"query": user_query, "previous_response": previous_response})
    ai_message = response["text"].strip()
    try:
        intent = int(ai_message)  # Convert extracted text to integer
        if intent not in [1, 2]:  
            intent = 1  # Default to 1 if invalid
    except ValueError:
        intent = 1

    state["intent"] = intent

    return state


workflow = StateGraph(ComplexState)

workflow.add_node("determine_intent", user_intent)
workflow.add_node("load_from_memory", load_memory)
workflow.add_node("generate_requirements", call_model)
workflow.add_node("save_to_memory", save_memory)

workflow.add_edge(START, "load_from_memory")  
workflow.add_edge("load_from_memory", "determine_intent")
workflow.add_edge("determine_intent", "generate_requirements")  
workflow.add_edge("generate_requirements", "save_to_memory")
workflow.add_edge("save_to_memory", END)  

agent = workflow.compile()


@req_router.post("/requirements", response_model=RequirementResponse)
async def requirements__endpoint(query: str = Form(...), files: List[UploadFile] = File([]), authorization: str = Header(None)):
    try:
        query_data = json.loads(query)

        resp = RequirementResponse()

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
                    doc_content += f"Document: {file_name}\n{text}\n"
                elif file_ext == '.docx':
                    text = extract_docx(io.BytesIO(req_data))
                    doc_content += f"Document: {file_name}\n{text}\n"

            input_msgs = {"count": 1, 
                        "messages": [HumanMessage(content=query_data.get('query', ''))],
                        "upload_doc": doc_content
                        }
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
        resp.response = f"Sorry, I could not generate a response. Please reach out to admin for assistance. \nError: {str(e)}"
        return resp

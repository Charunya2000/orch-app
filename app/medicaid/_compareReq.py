import json

from typing import List, Optional, TypedDict, Union
from fastapi import APIRouter, Header, Form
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


changeReq_router = APIRouter()
global_config = Config()


from app.medicaid.medicaid_utils import (
    save_to_blob, 
    load_from_blob, 
    rag_search,
    truncate_prompt,
    count_tokens
)

from app.medicaid.schema import RequirementRequest, RequirementResponse


llm = AzureChatOpenAI(
azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
api_key=global_config.AZURE_OPENAI_API_KEY,
api_version=global_config.AZURE_OPENAI_API_VERSION,
deployment_name=global_config.DEPLOYMENT_NAME_GEN,
openai_api_type="azure",
temperature=0.5,
max_tokens=5000,
timeout=None,
)


user_intent_template = """
        Role:
        You are an intent classifier agent. 
        Classification Criteria:

        Return 1 if the user asks for history, updates, changes or version comparison of a requirement.
        Return 2 when the user mentions a time frame or date(s) or year(s) or month(s).
        Return 3 if the user asks a follow-up question based on the previous response.
        Return 4 if the user inputs a generic or vague prompt.
        Return 5 if the user wants to change format of output or response.
        
        User query:{query}
        Previous Response: {previous_response}

        Respond with exactly one digit: 1, 2, 3, 4 or 5 (no extra text, explanations, or symbols).
    """




track_history_template = """
        User query: {query}
        Context: {context}

        Role:
        You are a regulatory requirements change tracking agent. 
        Your task is to track the history of the regulatory requirement over time. 
        You should focus on summarizing the historical evolution and past changes of the requirement.

        Instructions:
        1. Provide a concise history of the regulatory requirement, focusing on key milestones, changes, and developments over time.
        2. Include dates when a certain requirement update was enforced or updated.
        3. If necessary, ask for clarification or additional details about the requirement to ensure accuracy.
        
        Respond in a clear, detailed, and accurate manner, focusing on the timeline of significant changes or updates.

        Respond with the versions history for the requirement in chronological order, including key regulatory milestones and important changes.

        Include all 'Reference Documentation' links as a list at the end of the response.

        Please respond with UTF-8 encoding and return formatted markdown. For tables, return them as raw Markdown tables (not inside code blocks).
    """

recent_update_template = """
        User query: {query}
        Context: {context}

        Role:
        You are a regulatory requirements change tracking agent. 

        Do one of the following: 
        If the user asks for updates without mentioning a date, years, months or time frame, track down the entire history of changes and summarize changes/updates in chronological order.
        Else if, the user asks for updates on a specific date, **ONLY** respond with the summary of updates made on that date.
        Else if, the user asks for updates in a specific time frame or in certain years or months, **ONLY** respond with the summary of updates made in that time frame or years or months in chronological order.

        Include dates when updates were enforced.
        Provide response in a clear, detailed, and accurate manner, focusing on the recent changes or updates.
        Include all 'Reference Documentation' links as a list at the end of the response.

        Please respond with UTF-8 encoding and return formatted markdown. For tables, return them as raw Markdown tables (not inside code blocks).
    """

version_comparison_template = """
        User query: {query}
        Context: {context}

        Role:
        You are a regulatory requirements version comparison agent. 
        Your task is to extract regulatory requirements for specified topic from the context, and produce one on one comparison between versions of extracted requirements.
        Compare past version of the requirement with the updated version of the requirement.
        If you are asked to compare versions of requirements across documents, then produce comparison result of requirements in recent document vs older document. 
        Compare versions in chronological order. 

        Include dates when updates or new versions were enforced.

        Produce output in the following format:
        - Table output
        - RCM Document ID | Section Title | Regulatory Requirement | Requirement Change Description | Regulatory Requirement Type | Relevant Past Legislations
        - RCM Document ID should be Document Name (APLXXXX in case of APLs))
        - Section Title is the section of the document from which requirement is extracted
        - Regulatory Requirement should be the updated version of the requirement 
        - Relevant Past Legislation should be previous version of requirement 

        Provide response in a concise, clear, and accurate manner, focusing on the recent changes or updates.

        Include all relevant 'Reference Documentation' links as a list at the end of the response.
            
        Return tables as raw mardown. Do not include the table in code blocks.                
    """

generic_template = """
        Role:
        You are a 'regulatory compliance requirements' assistant. You are responding to a general query.
        
        "User query": {query}
    """


followup_prompt = PromptTemplate(
    template="""
    - **Previous Response:** {previous_response}  
    - **User Query:** {query}  
    - **Additional Context:** {add_context}

    You are responding to a follow-up question on the previous response.
    **Answer:**

    Include all relevant 'Reference Documentation' links as a list at the end of the response.
    """,
    input_variables=["previous_response", "query", "add_context"]
)


class ComplexState(TypedDict, total=False):
    count: int
    messages: List[Union[HumanMessage, AIMessage]]  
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
    print(f"Loaded Previous Response from Blob for user {user_id}")

    if count_tokens(previous_response) > 4000:
        previous_response = truncate_prompt(previous_response, max_tokens=4000)
    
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
        if intent not in [1, 2, 3, 4]:  
            intent = None 
    except ValueError:
        intent = None
        print("Value Error: User intent not recognized")

    state["intent"] = intent

    return state


def call_model(state: ComplexState) -> ComplexState:

    try:
        user_query = state["messages"][0].content
    except:
        response = {"text": "How can I help you today? Please enter a valid prompt to proceed."}
    intent = state.get("intent", None)
    print(f"User Intent: {intent}")
    previous_response = state.get("previous_response", None)
    links_ = ""

    if intent in [1,2,4]:
        context,links = rag_search(user_query)
    elif intent == 3: 
        context,links = rag_search(str(previous_response))

    if intent in [1,2,3]:
        for link in links:
            links_ += link + "\n"
        context = context + "\n\n Reference Documents Links: \n" + links_
    context_token_limit = 128000 - 1 - count_tokens(previous_response)
    if count_tokens(context) > context_token_limit:
        context = truncate_prompt(context, max_tokens=context_token_limit)
    
    if intent == 1:
        prompt = PromptTemplate(template=version_comparison_template, input_variables=["query", "context"])
        chain = LLMChain(llm=llm, prompt=prompt)
        response = chain.invoke({"query": user_query, "context": context})
        state["previous_response"] = f"{context}\n{response['text'].strip()}"
    elif intent == 2:
        prompt = PromptTemplate(template=recent_update_template, input_variables=["query", "context"])
        chain = LLMChain(llm=llm, prompt=prompt)
        response = chain.invoke({"query": user_query, "context": context})
        state["previous_response"] = f"{context}\n{response['text'].strip()}"
    elif intent == 3:
        chain = LLMChain(llm=llm, prompt=followup_prompt)
        response = chain.invoke({"previous_response": previous_response, "query": user_query, "add_context": context})
        state["previous_response"] = response["text"].strip()
    elif intent == 4:
        prompt = PromptTemplate(template=generic_template, input_variables=["query"])
        chain = LLMChain(llm=llm, prompt=prompt)
        response = chain.invoke({"query": user_query})
        state["previous_response"] = response["text"].strip()
    else:
        response = {"text": "I could not determine your intent."}


    new_message = AIMessage(content=response["text"].strip())  
    state["messages"].append(new_message)
    print(state["messages"])
    state["count"] += 1  

    return state


workflow = StateGraph(ComplexState)

workflow.add_node("determine_intent", user_intent)
workflow.add_node("load_from_memory", load_memory)
workflow.add_node("track_requirement", call_model)
workflow.add_node("save_to_memory", save_memory)

workflow.add_edge(START, "load_from_memory")  
workflow.add_edge("load_from_memory", "determine_intent")
workflow.add_edge("determine_intent", "track_requirement")  
workflow.add_edge("track_requirement", "save_to_memory")
workflow.add_edge("save_to_memory", END)  

agent = workflow.compile()


@changeReq_router.post("/changeReq", response_model=RequirementResponse)
async def compareReq__endpoint(query: str = Form(...), authorization: str = Header(None)):
    try:
        query_data = json.loads(query)

        resp = RequirementResponse()

        user_id = query_data.get('nuid', '')
        config = {
                "configurable": {
                "user_id": user_id
            }
        }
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

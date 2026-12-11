import json
import asyncio
import os

from typing import List, Optional
from fastapi import APIRouter, Header, Form
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from langchain_mcp_adapters.tools import load_mcp_tools
from langchain_openai import AzureChatOpenAI

from pydantic import BaseModel

from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings
from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient

from langchain.docstore.document import Document




from app.hi_pos.utils import save_to_blob, load_from_blob

from app.config import Config
global_config = Config()

kpif_router = APIRouter()

async def run_tool(tool, params: dict) -> str:
            results = await asyncio.gather(tool.ainvoke(params))
            result = results[0]
            if hasattr(result, 'content'):
                return result.content
            return str(result)



class RequirementResponse(BaseModel):
    response: Optional[str] = None

# Update server parameters with environment variables
def create_server_params(script_path):
    # Set up environment for child processes
    env = os.environ.copy()
    # Add project root to PYTHONPATH to ensure imports work in subprocess
    env["PYTHONPATH"] = base_dir
    
    # Pass all environment variables to subprocess
    return StdioServerParameters(
        command="python",
        args=[script_path],
        env=env 
    )

# Verify script paths exist before creating server parameters
base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
brq_script_path = os.path.join(base_dir, "app/hi_pos/_getbrqs.py")
userstory_script_path = os.path.join(base_dir, "app/hi_pos/_userstory.py")


# Then replace your existing server params with these:
getbrqlist_server_params = create_server_params(brq_script_path)
user_story_server_params  = create_server_params(userstory_script_path)

# Check if scripts exist
if not os.path.exists(brq_script_path):
    print(f"Warning: BRQ script not found at {brq_script_path}")
if not os.path.exists(userstory_script_path):
    print(f"Warning: User story script not found at {userstory_script_path}")




'''
getbrqlist_server_params = StdioServerParameters(
    command="python",
    args=[brq_script_path]
)

user_story_server_params = StdioServerParameters(
    command="python",
    args=[userstory_script_path]
)



getbrqlist_server_params = StdioServerParameters(
    command="python",
    args=["app/hi_pos/_getbrqs.py"]
)

user_story_server_params = StdioServerParameters(
    command="python",
    args=["app/hi_pos/_userstory.py"]
)'''





llm = AzureChatOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
    deployment_name=global_config.DEPLOYMENT_NAME_GEN,
    openai_api_type="azure",
    temperature=0.3
)

@kpif_router.post("/kpifrouter", response_model=RequirementResponse)
async def router(query: str = Form(...), authorization: str = Header(None)):
    try:
        query_data = json.loads(query)
        user_id = query_data.get('nuid', '')
        smartnote_id = query_data.get('smartnote_id', '')
        document_list = query_data.get('document_list', [])     # List of all selected / checked documents 
        user_query = query_data.get('query', '')
        normalized_query = user_query.lower()

       
        # Logic for routing to the MCP server to retrieve list of impacted BRQs
        if any (keyword in normalized_query for keyword in ["get brq", "list brq", "impacted brq"]):
            print("Extracting Impacted BRQs")
            async with stdio_client(getbrqlist_server_params) as (read_b, write_b):
                    async with ClientSession(read_b, write_b) as getbrqlist_session:
                        await asyncio.gather(getbrqlist_session.initialize())
                        getbrqlist_tools = await load_mcp_tools(getbrqlist_session)
                        getbrqlist_tool = next((t for t in getbrqlist_tools if t.name == "getbrqlist_tool"), None)
                        if not getbrqlist_tool:
                            return RequirementResponse(response="The tool 'getbrqlist_tool' not found.")
                        getbrqlist_task = getbrqlist_tool.ainvoke({"smartnote_id": smartnote_id, 
                                                                "documents": document_list, 
                                                                "query": user_query})
                        getbrqlist_result = await asyncio.gather(getbrqlist_task)

                        print(getbrqlist_result)

                        brq_list_prompt = f"""
                        You are supposed to consolidate and return a numbered list of BRQs provided in the BRQ List.

                        BRQ List:
                        {getbrqlist_result}

                        Please generate a clear, concise, and friendly summary that integrates all relevant information based on the user's query:
                        "{user_query}"

                        At the end of the response, ask the user if they would like to generate a user story for any of the listed BRQs. 
                        If so, ask them to provide either the BRQ number from the list.
                        """
                    llm_response = await llm.ainvoke(brq_list_prompt)
                    save_to_blob(user_id, llm_response.content.strip(), blob_prefix="hipos/brqlist")    # Save the list of impacted BRQs 

                    return RequirementResponse(response=llm_response.content.strip())
        


        # Logic for routing to the MCP server for user story generation
        elif any(keyword in normalized_query for keyword in ["create user story", "generate user story"]):
            print("Creating USER STORY")
            async with stdio_client(user_story_server_params) as (read_r, write_r):
                async with ClientSession(read_r, write_r) as user_story_session:
                    await user_story_session.initialize()
                    user_story_tools = await load_mcp_tools(user_story_session)
                    user_story_tool = next((t for t in user_story_tools if t.name == "user_story_tool"), None)
                    if not user_story_tool:
                        return RequirementResponse(response="The tool 'user_story_tool' not found.")
                    
                    # Run the user story tool and get content
                    user_story_result = await run_tool(user_story_tool, {
                        "nuid": user_id, 
                        "smartnote_id": smartnote_id, 
                        "query": user_query, 
                        "documents": document_list
                    })
                    
                    brq_selected = load_from_blob(user_id=user_id, blob_prefix="hipos/selected_brq")
                    brq_list = load_from_blob(user_id=user_id, blob_prefix="hipos/brqlist")

                    check_if_brq_is_impacted_prompt = f"""Determine if the selected BRQ "{brq_selected}" exists in the BRQ list.
                    BRQ List: {brq_list}
                    If selected BRQ is found in the BRQ List, return "True".
                    Otherwise return "False".

                    Only return the string. Do not include extra words, whitespaces or characters.
                    """
                    check_if_brq_is_impacted_resp = await llm.ainvoke(check_if_brq_is_impacted_prompt)
                    check_if_brq_is_impacted = check_if_brq_is_impacted_resp.content.strip()

                    if check_if_brq_is_impacted == "True":
                        userstory_prompt = f"""
                        **If selected BRQ exists in the BRQ list and find data, then do the following**:
                        Present the user story to the user using the template format and guide the user on what to do next.

                        Here is the user story content:
                        {user_story_result}

                        Format response similar to the template below:

                        Here's your user story for BRQ {brq_selected}

                        Title: [Brief, concise title (3-7 words) that captures the main feature]
                        Description: [Detailed description of the feature or requirement]
                        Role: [Who will benefit from this feature]
                        Goal: [What the user wants to accomplish]
                        Value: [Business or user value delivered]
                        Acceptance Criteria: [Specific requirements that must be met]
                        Assumption: [Any assumptions made, if applicable]

                        Would you like me to generate a user story for another BRQ, or would you like to refine this user story?

                        **If selected BRQ does not exist in the BRQ list, then do the following**:
                        Do not respond with the user story. Just say that the BRQ that user selected does not exist in the BRQ list. 
                        It could be that the BRQ does not exist in the document or it's not among the impacted BRQs.
                        Ask them to enter a valid BRQ number to proceed.

                        Please response formatted markdown. Do not include extra characters.
                        """
                        llm_response = await llm.ainvoke(userstory_prompt)
                        save_to_blob(user_id, llm_response.content.strip(), blob_prefix="hipos/userstory")
                        return RequirementResponse(response=llm_response.content.strip())

                    elif check_if_brq_is_impacted == "False":
                        userstory_prompt = f"""Create a user story based on the given BRQ and its content.
                        Present the user story to the user and then guide the user on what to do next.

                        Here is the BRQ's content:
                        {user_story_result}

                        Format your response like this:

                        1. Start with: "Here's your user story for non-impacted BRQ {brq_selected}"
                        2. Display the user story as-is.
                        3. Then add a follow-up message inviting the user to either:
                        - Provide another BRQ number to generate a new story, or
                        - Ask for refinements to the current user story.

                        Be clear, helpful, and professional in tone.

                        Please response as plain text. Do not include extra characters.

                        **If selected BRQ does not exist in the AI Search, then do the following**:
                        Do not respond with the user story. Just say that the BRQ that user selected does not exist in the AI Search.
                        It could be that the BRQ does not exist in the document or it's not among the impacted BRQs.
                        Ask them to enter a valid BRQ number to proceed.

                        Please response as plain text. Do not include extra characters."""
                        
                        llm_response = await llm.ainvoke(userstory_prompt)
                        save_to_blob(user_id, llm_response.content.strip(), blob_prefix="hipos/userstory")
                        return RequirementResponse(response=llm_response.content.strip())

                            
                    
        # Logic for routing to the MCP server for user story generation
        elif any (keyword in normalized_query for keyword in ["refine", "revise", "improve", "update"]):
            user_story = load_from_blob(user_id=user_id, blob_prefix="hipos/userstory")

            refine_prompt = f"""Refine the following user story based on the intent and context of the provided user query.
            
            User Query:
            {query}
            
            Original User Story:
            {user_story}
            
            Make sure the updated story fully addresses the user's needs, enhances clarity, and includes any necessary improvements or additions.
            Always return the complete revised user story with all modifications applied.
            """
            llm_response = await llm.ainvoke(refine_prompt)
            save_to_blob(user_id, llm_response.content.strip(), blob_prefix="hipos/userstory")       # Save revised user story
            return RequirementResponse(response=llm_response.content.strip())
        
        else:
            guide_message = (
                "I'm here to help with your requirements! You can ask me to:\n"
                "1. Generate a list of impacted BRQs from your selected documents\n"
                "2. Create user stories for specific BRQs\n"
                "3. Refine existing user story responses\n\n"
                "Try phrasing your request related to one of these options."
            )
            return RequirementResponse(response=guide_message.strip())
        
    except Exception as e:
        error_message = (
            "I encountered an error processing your request. Please try one of the following:\n"
            "1. Generate a list of impacted BRQs from your selected documents\n"
            "2. Create user stories for specific BRQs\n"
            "3. Refine existing user story responses\n\n"
            "Please try again with one of these requests."
        )
        return RequirementResponse(response=error_message.strip())
         

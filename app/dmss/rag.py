import os

from langchain_core.documents import Document  
from langchain_core.prompts import PromptTemplate
from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient

import logging
logger = logging.getLogger(__name__)


from typing import List, Dict

from app.config import Config
from app.dmss._llm import HumanMessage, invoke_llm as dmss_invoke_llm
global_config = Config()

search_key = global_config.SEARCH_KEY
search_endpoint = global_config.SEARCH_ENDPOINT

embedding_model_name = global_config.DEPLOYMENT_NAME_EMBED
excel_index = "excel_idx"
docx_index = "dmss_001"


async def invoke_llm(prompt: str, **kwargs):
    return await dmss_invoke_llm([HumanMessage(content=prompt)], **kwargs)


def azure_search_retrieve(query: str, document_name: str, smartnote_id: str, document_type: str, top_k: int = 50) -> List[Document]:
    search_client = SearchClient(
        endpoint=global_config.SEARCH_ENDPOINT,
        index_name=excel_index,
        credential=AzureKeyCredential(global_config.SEARCH_KEY)
    )

    filter_expr = f"document_name eq '{document_name}' and document_type eq '{document_type}' and smartnote_id eq '{smartnote_id}'"

    results = search_client.search(
        search_text=query,
        filter=filter_expr,
        top=top_k, 
        search_fields=["content"],  
        select=["content", "document_name", "id", "sheet", "rowNum", "smartnote_id", "identifiers"]  
    )

    docs = []
    for result in results:
        metadata = {
            "source": result.get("document_name", "unknown"),
            "sheet": result.get("sheet"),
            "rowNum": result.get("rowNum"),
            "id": result.get("id"),
            "smartnote_id": result.get("smartnote_id"),
            "identifiers": result.get("identifiers")
        }
        content = result.get("content", "")
        docs.append(Document(page_content=content, metadata=metadata))

    return docs



def azure_search_retrieve_docx(query: str, document_name: str, document_type: str, smartnote_id: str, top_k: int = 100) -> List[Document]:
    search_client = SearchClient(
        endpoint=global_config.SEARCH_ENDPOINT,
        index_name=docx_index,
        credential=AzureKeyCredential(global_config.SEARCH_KEY)
    )

    filter_expr = f"document_name eq '{document_name}' and document_type eq '{document_type}' and smartnote_id eq '{smartnote_id}'"

    results = search_client.search(
        search_text=query,
        filter=filter_expr,
        top=top_k,
        select=["content", "document_name", "id", "smartnote_id"]
    )

    docs = []
    for result in results:
        metadata = {
            "document_name": result.get("document_name", ""),
            "id": result.get("id", ""),
            "smartnote_id": result.get("smartnote_id", "")
        }
        content = result.get("content", "")
        docs.append(Document(page_content=content, metadata=metadata))

    return docs


generation_prompt_template = PromptTemplate(
    input_variables=["context", "question"],
    template="""
You are a test analyst assistant. Use only the information provided in the context below to generate a test case in Markdown table format. Generate plain markdown output — do not enclose in strings or literals.

The context may include:
- **Sample test case(s)** (to guide structure and tone)
- **Assignment sheet** (optional)
- **Letters** (which contain the key data to extract and generate test case content)
- **Additional Context** (optional: to be used as additional source information)
- **User Notes** (optional: additional instructions or context for system)

---

### Instructions for Field Population:

- **Epic #:** Extract from User Prompt.
- **Requirement Ids:** Always return the following for this field: "Refer to Qtest Data"
- **Component/s:** Extract from user prompt. If it is not present in the user prompt, ask the user to enter it manually.
- **Affects/Versions:** Version info from the assignment sheet. If assignment sheet data is absent, ask the user to enter it manually or extract from user prompt.
- **Test Case Created By:** Extract from User Prompt. If user prompt does not contain the name of the user or person creating test case, print "Replace with your name"
- **Test Case Name:** Extract from User Prompt.
- **Description:** High-level overview of the test. Keep it limited to 3-4 words..
- **Step Description:** A step-by-step breakdown of the testing process using a numbered list format. Steps should be logically organized from start to finish. Include specific variable names, variable examples, and conditional logic checks as specified in the letter/business template.
- **Expected Result:** What should happen after each step. Be precise. Each step should have a corresponding result reflecting the conditions, variables, and business rules from the letter/business template.
- **Test Case Type:** First try to extract it from the user prompt. If not present in user prompt, logically pick one of the following: "Functional", "Integration", "Regression", "Manual".
- **Test Case Status:** Set as "New" for generated cases unless specified.
- **Test Case Priority:** First try to extract it from the user prompt. If not present in user prompt, logically pick one of the following: "High", "Medium", or "Low".
- **Test Phase:** Use test phase (e.g. "System", "Regression", "UAT") from test case template.
- **Planned Execution Date:** First try to extract it from the user prompt. If not present in user prompt, use date related to the Epic number or test case from assignment sheet if given. If not, leave blank or write "TBD".

---

### Table Format:

- Write each item for 'Step Description' in one cell. For example, step 1 and step 2 should be split in two horizontal cells. 
- Produce each result for 'Expected Result' in one cell, corresponding to the related step.
- All other columns should have merged rows for corresponding cells.

For all fields from Description to Planned Execution Date, follow the **tone and structure of the sample test case template**, but ensure the **content is generated from the data found in the letters**.

### Generate the answer in accordance with the user query.

### Output Format (Markdown Table):

| Epic # | Requirement Ids | Component/s | Affects/Versions | Test Case Created By | Test Case Name | Description | Step Description | Expected Result | Test Case Type | Test Case Status | Test Case Priority | Test Phase | Planned Execution Date |
|--------|-----------------|-------------|------------------|----------------------|----------------|-------------|------------------|-----------------|----------------|------------------|--------------------|------------|-----------------------|

---

### Context:
{context}

---

### User Prompt:
{question}

---

### Answer:
""".strip()
)


extraction_prompt_template = PromptTemplate(
    input_variables=["context", "question"],
    template="""
You are a test analyst assistant. Use only the information provided in the context below to extract a test case from given context in Markdown table format. Generate plain markdown output — do not enclose in strings or literals.

The context may include:
- **Sample test case(s)** (containing test case(s) content)
- **Additional notes**

---

Extract all content from the context, in the same order as it appears, corresponding to the test case(s) or epic number(s) explicitly mentioned in the user prompt.

### Table Format:

- Write each item for 'Step Description' in one cell. For example, step 1 and step 2 should be split in two horizontal cells. 
- Produce each result for 'Expected Result' in one cell, corresponding to the related step.
- All other columns should have merged rows for corresponding cells.
- Make sure that the printed steps are in logical, chronological order.

### Generate the answer in accordance with the user query.

### Output Format (Markdown Table):

| Epic # | Requirement Ids | Component/s | Affects/Versions | Test Case Created By | Test Case Name | Description | Step Description | Expected Result | Test Case Type | Test Case Status | Test Case Priority | Test Phase | Planned Execution Date |
|--------|-----------------|-------------|------------------|----------------------|----------------|-------------|------------------|-----------------|----------------|------------------|--------------------|------------|-----------------------|

---

### Context:
{context}

---

### User Prompt:
{question}

---

### Answer:
""".strip()
)


other_prompt_template = PromptTemplate(
    input_variables=["context", "question"],
    template="""
Act as a test analyst assistant when generating responses. 

Answer user query using the context provided. 

### User query:
{question}

### Context:
{context}

### Answer:
""".strip()
)

def retrieve_and_collect(
    doc_names: List[str],
    content_list: List[str],
    doc_type: str,
    question: str,
    smartnote_id: str
):
    for doc_name in doc_names:
        ext = os.path.splitext(doc_name)[1].lower()  # e.g., ".docx", ".xlsx", ".pdf"

        if ext == ".docx":
            retrieved_docs = azure_search_retrieve_docx(
                query=question,
                document_name=doc_name,
                smartnote_id=smartnote_id,
                document_type=doc_type 
            )
        else:
            retrieved_docs = azure_search_retrieve(
                query=question,
                document_name=doc_name,
                smartnote_id=smartnote_id,
                document_type=doc_type  # important: required for filtering in azure_search_retrieve
            )

        if not retrieved_docs:
            print(f"[WARN] No documents retrieved for {doc_type} '{doc_name}'")
            continue

        for doc in retrieved_docs:
            content_list.append(doc.page_content)
        print(f"[INFO] Retrieved {len(retrieved_docs)} documents for {doc_type} '{doc_name}'")



async def rag_azure_pipeline(
    question: str,
    smartnote_id: str,
    assignment_sheet_names: List[str],
    letters_names: List[str],
    test_case_template_names: List[str],
    uploaded_notes: List[str],
    messages: List[Dict[str, str]]
):
    
    assistant_msg = [msg.content for msg in messages if msg.role == "assistant"]
    

    assignment_sheets_content = []
    letters_content = []
    test_case_templates_content = []
    uploaded_notes_content = []

    logger.info(f"RAG AZ Pipeline started...")
    if assignment_sheet_names != "":
        retrieve_and_collect(assignment_sheet_names, assignment_sheets_content, "assignment_sheet", question, smartnote_id)
    retrieve_and_collect(test_case_template_names, test_case_templates_content, "test_case_template", question, smartnote_id)
    retrieve_and_collect(letters_names, letters_content, "letter", question, smartnote_id)
    retrieve_and_collect(uploaded_notes, uploaded_notes_content, "uploaded_notes", question, smartnote_id)

    normalized_query = question.lower()
    context_parts = []

    if any(keyword in normalized_query for keyword in ["extract", "retrieve", "pull", "get"]):
        print(f"Executing content extraction block for query: {question}")

        if not test_case_templates_content:
            return {"content": "No relevant documents found for the specified document names."}

        for content in test_case_templates_content:
            context_parts.append(content)

        context = "\n\n".join(context_parts)
        prompt = extraction_prompt_template.format(context=context, question=question)
        response = await invoke_llm(prompt)
        return response

    elif any(keyword in normalized_query for keyword in ["produce", "create", "generate"]):
        print(f"Executing content generation block for query: {question}")

        if test_case_templates_content:
            template_text = "\n\n**Test Case Template:**\n" + "\n\n".join(test_case_templates_content)
            context_parts.append(template_text)

        if assignment_sheets_content:
            assignment_text = "\n\n**Assignment Sheet:**\n" + "\n\n".join(assignment_sheets_content)
            context_parts.append(assignment_text)

        if letters_content:
            letter_text = "\n\n**Letters:**\n" + "\n\n".join(letters_content)
            context_parts.append(letter_text)

        if assistant_msg:
            msg_text = "\n\n**Additional Context:**\n" + "\n\n".join(assistant_msg)
            context_parts.append(msg_text)

        if uploaded_notes_content:
            uploaded_notes_text = "\n\n**User Notes:**\n" + "\n\n".join(uploaded_notes_content)
            context_parts.append(uploaded_notes_text)

        if not context_parts:
            return "No relevant documents found to generate the test case."
        
        context = "\n\n".join(context_parts)
        prompt = generation_prompt_template.format(context=context, question=question)
        response = await invoke_llm(prompt)
        return response

    else:
        if test_case_templates_content:
            template_text = "\n\n**Test Case Template:**\n" + "\n\n".join(test_case_templates_content)
            context_parts.append(template_text)

        if assignment_sheets_content:
            assignment_text = "\n\n**Assignment Sheet:**\n" + "\n\n".join(assignment_sheets_content)
            context_parts.append(assignment_text)

        if letters_content:
            letter_text = "\n\n**Letters:**\n" + "\n\n".join(letters_content)
            context_parts.append(letter_text)

        if assistant_msg:
            msg_text = "\n\n**Additional Context:**\n" + "\n\n".join(assistant_msg)
            context_parts.append(msg_text)

        if uploaded_notes_content:
            uploaded_notes_text = "\n\n**User Notes:**\n" + "\n\n".join(uploaded_notes_content)
            context_parts.append(uploaded_notes_text)

        context = "\n\n".join(context_parts)
        prompt = other_prompt_template.format(context=context, question=question)
        response = await invoke_llm(prompt)
        return response

    
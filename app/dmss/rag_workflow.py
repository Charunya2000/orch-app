import base64
import os
import json
import asyncio
import time
import httpx
from langchain_core.documents import Document  
from langchain_core.prompts import PromptTemplate
from azure.core.credentials import AzureKeyCredential
from azure.search.documents.aio import SearchClient as AsyncSearchClient
import sys
import logging                       
from docx import Document as DocxDocument       
from typing import List, Dict, Optional
from app.config import Config
from app.dmss._llm import HumanMessage, invoke_llm as dmss_invoke_llm
from app.dmss.qr_detection import scan_docx_for_qr

logger = logging.getLogger("dmss_rag_workflow")
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    handler.setFormatter(formatter)
    logger.addHandler(handler)

logger.info("DMSS RAG Workflow logger initialized")

global_config = Config()

search_key = global_config.SEARCH_KEY
search_endpoint = global_config.SEARCH_ENDPOINT

embedding_model_name = global_config.DEPLOYMENT_NAME_EMBED
excel_index = "excel_idx"
docx_index = "dmss_001"
metadata_index = "dmss_metadata"
TEMPLATE_SEARCH_PAGE_SIZE = 1000
LETTER_SEARCH_PAGE_SIZE = 1000

async def invoke_llm(prompt: str, **kwargs):
    return await dmss_invoke_llm([HumanMessage(content=prompt)], **kwargs)

# Async version of azure_search_retrieve
async def azure_search_retrieve_async(query: str, document_name: str, smartnote_id: str, document_type: str, top_k: int = 50) -> List[Document]:
    async with AsyncSearchClient(
        endpoint=search_endpoint,
        index_name=excel_index,
        credential=AzureKeyCredential(search_key)
    ) as search_client:
        filter_expr = f"document_name eq '{document_name}' and document_type eq '{document_type}' and smartnote_id eq '{smartnote_id}'"
        docs = []
        is_template = document_type == "test_case_template"
        page_size = TEMPLATE_SEARCH_PAGE_SIZE if is_template else top_k
        skip = 0

        while True:
            results = await search_client.search(
                search_text="*" if is_template else query,
                filter=filter_expr,
                top=page_size,
                skip=skip if is_template else None,
                search_fields=["content"],
                select=["content", "document_name", "id", "sheet", "rowNum", "smartnote_id", "identifiers"]
            )

            page_docs = []
            async for result in results:
                metadata = {
                    "source": result.get("document_name", "unknown"),
                    "sheet": result.get("sheet"),
                    "rowNum": result.get("rowNum"),
                    "id": result.get("id"),
                    "smartnote_id": result.get("smartnote_id"),
                    "identifiers": result.get("identifiers")
                }
                content = result.get("content", "")
                page_docs.append(Document(page_content=content, metadata=metadata))

            docs.extend(page_docs)
            if not is_template or len(page_docs) < page_size:
                break
            skip += len(page_docs)

        return docs


# Async version of azure_search_retrieve_docx
async def azure_search_retrieve_docx_async(query: str, document_name: str, document_type: str, smartnote_id: str, top_k: int = 100) -> List[Document]:
    async with AsyncSearchClient(
        endpoint=search_endpoint,
        index_name=docx_index,
        credential=AzureKeyCredential(search_key)
    ) as search_client:
        filter_expr = f"document_name eq '{document_name}' and document_type eq '{document_type}' and smartnote_id eq '{smartnote_id}'"

        is_letter = document_type == "letter"
        results = await search_client.search(
            search_text="*" if is_letter else query,
            filter=filter_expr,
            top=LETTER_SEARCH_PAGE_SIZE if is_letter else top_k,
            select=["content", "document_name", "id", "smartnote_id"]
        )

        docs = []
        if is_letter:
            async for page in results.by_page():
                async for result in page:
                    metadata = {
                        "document_name": result.get("document_name", ""),
                        "id": result.get("id", ""),
                        "smartnote_id": result.get("smartnote_id", "")
                    }
                    docs.append(Document(page_content=result.get("content", ""), metadata=metadata))
            docs.sort(key=_docx_item_order)
        else:
            async for result in results:
                metadata = {
                    "document_name": result.get("document_name", ""),
                    "id": result.get("id", ""),
                    "smartnote_id": result.get("smartnote_id", "")
                }
                docs.append(Document(page_content=result.get("content", ""), metadata=metadata))

        return docs


def _docx_item_order(doc: Document) -> tuple:
    """Recover document order from IDs created by run_docx_index."""
    metadata = doc.metadata
    item_order = float("inf")
    encoded_id = metadata.get("id", "")
    try:
        raw_id = base64.urlsafe_b64decode(encoded_id.encode("ascii")).decode("utf-8")
        prefix = f"{metadata.get('document_name', '')}-item-"
        suffix = f"-{metadata.get('smartnote_id', '')}"
        if raw_id.startswith(prefix) and raw_id.endswith(suffix):
            item_order = int(raw_id[len(prefix):-len(suffix)])
    except (ValueError, UnicodeDecodeError):
        pass
    return item_order, encoded_id


def _template_row_order(doc: Document) -> tuple:
    row_num = doc.metadata.get("rowNum")
    try:
        numeric_row_num = int(row_num)
    except (TypeError, ValueError):
        numeric_row_num = 2**63 - 1
    return (
        doc.metadata.get("source", ""),
        numeric_row_num,
        doc.metadata.get("id", ""),
    )


def _remove_test_case_name_line(content: str) -> str:
    return "\n".join(
        line for line in content.splitlines()
        if not line.strip().casefold().startswith("test case name:")
    ).strip()


# Async version of retrieve_and_collect
async def retrieve_and_collect_async(
    doc_names: List[str],
    content_list: List[str],
    doc_type: str,
    question: str,
    smartnote_id: str,
    extract_steps: bool = False
) -> tuple[int, List[Dict]]:
    """
    Retrieve documents and collect content asynchronously.
    For test_case_template: optionally extracts and returns structured steps when extract_steps=True.
    Returns tuple of (step_count, structured_steps).
    """
    total_step_count = 0
    structured_steps = []
    
    tasks = []
    for doc_name in doc_names:
        ext = os.path.splitext(doc_name)[1].lower()

        if ext == ".docx":
            task = azure_search_retrieve_docx_async(
                query=question,
                document_name=doc_name,
                smartnote_id=smartnote_id,
                document_type=doc_type 
            )
        else:
            task = azure_search_retrieve_async(
                query=question,
                document_name=doc_name,
                smartnote_id=smartnote_id,
                document_type=doc_type
            )
        tasks.append((doc_name, task))

    results = await asyncio.gather(*[task for _, task in tasks], return_exceptions=True)
    
    all_template_docs = []

    for (doc_name, _), retrieved_docs in zip(tasks, results):
        if isinstance(retrieved_docs, Exception):
            logger.error(f"[ERROR] Failed to retrieve {doc_type} '{doc_name}': {retrieved_docs}")
            continue
            
        if not retrieved_docs:
            logger.warning(f"[WARN] No documents retrieved for {doc_type} '{doc_name}'")
            continue

        if doc_type == "test_case_template":
            retrieved_docs.sort(key=_template_row_order)

        for doc in retrieved_docs:
            if doc_type == "letter":
                if '_' in doc_name:
                    letter_id = doc_name.split('_')[0]
                else:
                    letter_id = os.path.splitext(doc_name)[0]
                formatted_content = f"[Letter ID: {letter_id}]\n{doc.page_content}"
            elif doc_type == "test_case_template":
                template_content = _remove_test_case_name_line(doc.page_content)
                formatted_content = f"[Template: {doc_name}]\n{template_content}"
            else:
                formatted_content = f"[{doc_type}: {doc_name}]\n{doc.page_content}"
            
            content_list.append(formatted_content)

        if doc_type == "test_case_template":
            all_template_docs.extend(retrieved_docs)

        logger.info(f"[INFO] Retrieved {len(retrieved_docs)} chunks for {doc_type} '{doc_name}'")
    
    if doc_type == "test_case_template" and all_template_docs and extract_steps:
       # ── Sort by document order before extracting steps ────────────────
        all_template_docs.sort(key=lambda d: (
            d.metadata.get("source", ""),
            int(d.metadata.get("rowNum", 0)) if d.metadata.get("rowNum") else 0,
            d.metadata.get("id", "")
        ))
        extracted = await extract_test_steps_from_docs(all_template_docs)
        total_step_count = extracted.get("total_steps", 0)
        structured_steps = extracted.get("steps", [])

    return total_step_count, structured_steps


gen_prompt_template = PromptTemplate(
    input_variables=["context", "test_case_name", "expected_steps", "has_template_match", "step_count_instruction"],
    template="""
    Based only on the context below, generate **one detailed test case** in JSON format for the test case name provided.

    ---

    ### Test Case Matching Logic:

    - If the test case name **resembles** a test case name in the **Test Case Template**, treat it as a match.
    - When a match is found:
        - Extract the **Description**, **Step Description**, and **Expected Result** from the **Test Case Template**.
        - Ensure the number of steps in the output matches the number of steps in the matched template.
        - Populate specific variables (e.g., [VARIABLE_NAME] or *VARIABLE*), conditional logic rules (e.g., IF/THEN/ELSE, region codes, member types), and letter blocks found in the **Letters** context into the step descriptions and expected results.
    - If no match is found:
        - Generate test cases using content from **Letters**, **Additional Context**, or **User Notes**.
        - Ensure all relevant variables, conditional logic rules, and letter blocks from the source letter/business template are explicitly tested in the generated steps and expected results.

    ### Expected Output Format:
    {{
    "test_case_name": "<name>",
    "steps": [
        {{
        "description": "<step 1>",
        "step_description": ["Step 1: step 1a", "Step 2: step 1b", "Step 3: step 1c"],
        "expected_result": "<expected result 1>"
        }},
        {{
        "description": "<step 2>",
        "step_description": ["Step 1: step 2a", "Step 2: step 2b", "Step 3: step 2c"],
        "expected_result": "<expected result 2>"
        }}
    ]
    }}

    ---
    ### Instructions:
    - **IMPORTANT**: step_description must be an array of strings, where each string is a sub-step
    - Each sub-step should start with "Step X: " followed by a complete sentence or instruction
    - Populate specific variables (e.g., [VARIABLE_NAME] or *VARIABLE*), conditional logic rules (e.g., IF/THEN/ELSE, region codes, member types), and letter blocks found in the **Letters** context into the step descriptions and expected results.
    {step_count_instruction}
    - Only include steps that are directly related to testing "{test_case_name}"
    - Do not add filler or generic steps just to reach a certain count
    - Do not include explanations, headings, or markdown.
    - Return only valid JSON (no markdown code fences).
    - Ensure JSON is syntactically correct and complete.

    ---
    ### Test Case Name to process:
    {test_case_name}

    ---
    ### Context:
    {context}

    ---
    """
)

# Prompt to extract structured test steps from template
extract_steps_prompt = PromptTemplate(
    input_variables=["template_content"],
    template="""
    You are analyzing a test case template document. Extract all test steps from the content below.

    For each test step found, classify it into one of these check types:
    - "content"  : checks for text, variables, spelling, URLs, phone numbers
    - "format"   : checks for bold, italic, font size, font name, alignment, spacing
    - "image"    : checks for logo, QR code, signature images, photos
    - "margin"   : checks for page margins, indentation, page size
    - "header"   : checks for header content, header formatting
    - "footer"   : checks for footer content, page numbers
    - "structure": checks for headings, paragraph breaks, page breaks, tables

    Return a JSON object in this exact format:
    {{
        "total_steps": <number>,
        "steps": [
            {{
                "step_number": 1,
                "step_description": "<exact step text from template>",
                "check_type": "<one of the types above>",
                "target": "<what specifically is being checked e.g. 'logo', 'subject_line', 'member_name'>",
                "location": "<where in document: 'header', 'footer', 'body', 'all'>",
                "expected_result": "<what the expected outcome is if mentioned in template, else empty string>"
            }}
        ]
    }}

    Rules:
    - Extract ALL steps found
    - EXCLUDE these two steps entirely - they will be added automatically:
        * Any step that is "End of test case"
        * Any step that starts with "Ensure the PDF is successfully generated"
    - Use exact wording from the template for step_description
    - Use the expected_result text EXACTLY as written in the template if present, else use empty string ""
    - Return only valid JSON, no markdown, no explanation

    ---
    ### Template Content:
    {template_content}
    ---
    """
)

extract_grouped_test_cases_prompt = PromptTemplate(
    input_variables=["template_content"],
    template="""
    You are analyzing a test case template document that may contain ONE OR MANY test cases.

    Identify each distinct test case in the template and extract ONLY the steps that belong to that test case.

    For each test step found, classify it into one of these check types:
    - "content"  : checks for text, variables, spelling, URLs, phone numbers
    - "format"   : checks for bold, italic, font size, font name, alignment, spacing
    - "image"    : checks for logo, QR code, signature images, photos
    - "margin"   : checks for page margins, indentation, page size
    - "header"   : checks for header content, header formatting
    - "footer"   : checks for footer content, page numbers
    - "structure": checks for headings, paragraph breaks, page breaks, tables

    Return a JSON object in this exact format:
    {{
        "test_cases": [
            {{
                "test_case_name": "<exact test case name from template>",
                "steps": [
                    {{
                        "step_number": 1,
                        "step_description": "<exact step text from template>",
                        "check_type": "<one of the types above>",
                        "target": "<what specifically is being checked>",
                        "location": "<where in document: 'header', 'footer', 'body', 'all'>",
                        "expected_result": "<expected outcome if mentioned, else empty string>"
                    }}
                ]
            }}
        ]
    }}

    Rules:
    - If the template contains only one test case, return exactly one test case object
    - If the template contains multiple test cases, return one object per distinct test case
    - Keep the original test case order from the template
    - Keep the original step order within each test case
    - EXCLUDE these two steps entirely - they will be added automatically later:
        * Any step that is "End of test case"
        * Any step that starts with "Ensure the PDF is successfully generated"
    - Use exact wording from the template for test_case_name and step_description when possible
    - Return only valid JSON, no markdown, no explanation

    ---
    ### Template Content:
    {template_content}
    ---
    """
)

def strip_markdown_fences(content: str) -> str:
    """
    Strips markdown code fences from LLM response.
    Handles ```json ... ``` and ``` ... ``` patterns.
    """
    content = content.strip()
    # Remove opening fence (```json or ```)
    if content.startswith("```"):
        content = content[content.index("\n") + 1:]
    # Remove closing fence
    if content.endswith("```"):
        content = content[:content.rindex("```")]
    return content.strip()


def _truncate_text(text: str, max_chars: int) -> str:
    if not text or len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n...[truncated for timeout fallback]"


FULL_CONTEXT_CHAR_BUDGET = 14000
COMPRESSED_CONTEXT_CHAR_BUDGET = 9000
MIDDLE_STEP_CHUNK_SIZE = 6
MIDDLE_STEP_CONCURRENCY = 6


def _build_generation_context(
    test_case_templates_content: list[str],
    letters_content: list[str],
    assistant_msg: list[str],
    uploaded_notes_content: list[str],
    letter_metadata: dict,
    compressed: bool = False,
) -> str:
    budget = COMPRESSED_CONTEXT_CHAR_BUDGET if compressed else FULL_CONTEXT_CHAR_BUDGET
    remaining = budget
    context_sections = []

    def _take_section(title: str, parts: list[str], max_items: int, per_item_chars: int) -> None:
        nonlocal remaining
        if remaining <= 0 or not parts:
            return

        selected = []
        for part in parts[:max_items]:
            if remaining <= 0:
                break
            cleaned = _truncate_text(part, per_item_chars)
            selected.append(cleaned)

        if not selected:
            return

        section_text = f"\n\n**{title}:**\n" + "\n\n".join(selected)
        if len(section_text) > remaining:
            section_text = _truncate_text(section_text, remaining)

        context_sections.append(section_text)
        remaining -= len(section_text)

    template_parts = list(test_case_templates_content or [])
    letter_parts = list(letters_content or [])
    assistant_parts = list(assistant_msg or [])
    note_parts = list(uploaded_notes_content or [])

    if compressed:
        _take_section("Test Case Template", template_parts, max_items=6, per_item_chars=1200)
        _take_section("Letters", letter_parts, max_items=10, per_item_chars=1000)
        _take_section("Additional Context", assistant_parts, max_items=4, per_item_chars=800)
        _take_section("User Notes", note_parts, max_items=4, per_item_chars=800)
    else:
        _take_section("Test Case Template", template_parts, max_items=10, per_item_chars=1800)
        _take_section("Letters", letter_parts, max_items=16, per_item_chars=1300)
        _take_section("Additional Context", assistant_parts, max_items=8, per_item_chars=1200)
        _take_section("User Notes", note_parts, max_items=8, per_item_chars=1200)

    if remaining > 0 and letter_metadata:
        trimmed_for_context = {
            "has_logo":         letter_metadata.get("has_logo"),
            "has_qr_code":      letter_metadata.get("has_qr_code"),
            "qr_code_status":   letter_metadata.get("qr_code_status", "unknown"),
            "image_count":      letter_metadata.get("image_count"),
            "margins":          letter_metadata.get("margins"),
            "page_size":        letter_metadata.get("page_size"),
            "header":           letter_metadata.get("header"),
            "footer":           letter_metadata.get("footer"),
            "headings_count":   len(letter_metadata.get("headings", [])),
            "tables_count":     len(letter_metadata.get("tables", [])),
            "paragraphs_count": len(letter_metadata.get("paragraphs", [])),
        }
        meta_text = f"\n\n**Letter Formatting Metadata:**\n{json.dumps(trimmed_for_context, indent=2)}"
        if len(meta_text) > remaining:
            meta_text = _truncate_text(meta_text, remaining)
        context_sections.append(meta_text)

    return "\n\n".join(context_sections)


def _fixed_start_step() -> Dict:
    return {
        "description": "Ensure the PDF is successfully generated and viewable",
        "step_description": [
            "Step 1: Generate the PDF from the document.",
            "Step 2: Open the PDF to confirm it is viewable and free of errors."
        ],
        "expected_result": [
            "Step 1: PDF is generated successfully.",
            "Step 2: PDF is viewable and free of errors."
        ]
    }


def _fixed_end_step() -> Dict:
    return {
        "description": "End of test case.",
        "step_description": [
            "Step 1: Review all test steps for completion.",
            "Step 2: Document any discrepancies or issues found and conclude the test case."
        ],
        "expected_result": [
            "Step 1: All test steps are reviewed and completed.",
            "Step 2: Discrepancies are documented and the test case is concluded."
        ]
    }


def _build_deterministic_steps_from_structured(structured_steps: List[Dict]) -> List[Dict]:
    steps = [_fixed_start_step()]

    for idx, src in enumerate(structured_steps, start=1):
        desc = (src.get("step_description") or src.get("description") or f"Validate extracted step {idx}").strip()
        check_type = (src.get("check_type") or "content").strip()
        target = (src.get("target") or "document content").strip()
        template_expected = (src.get("expected_result") or "").strip()

        expected_step_1 = f"Step 1: '{desc}' is validated in the generated PDF."
        expected_step_2 = f"Step 2: {target} passes the expected {check_type} check."
        if template_expected:
            expected_step_2 = f"Step 2: {template_expected}"

        steps.append({
            "description": desc,
            "step_description": [
                f"Step 1: Locate the relevant section for '{desc}' in the generated PDF.",
                f"Step 2: Verify the expected {check_type} behavior for {target}."
            ],
            "expected_result": [
                expected_step_1,
                expected_step_2
            ]
        })

    steps.append(_fixed_end_step())
    return steps


def _build_deterministic_middle_step(src: Dict, idx: int) -> Dict:
    desc = (src.get("step_description") or src.get("description") or f"Validate extracted step {idx}").strip()
    check_type = (src.get("check_type") or "content").strip()
    target = (src.get("target") or "document content").strip()
    template_expected = (src.get("expected_result") or "").strip()

    expected_step_1 = f"Step 1: '{desc}' is validated in the generated PDF."
    expected_step_2 = f"Step 2: {target} passes the expected {check_type} check."
    if template_expected:
        expected_step_2 = f"Step 2: {template_expected}"

    return {
        "description": desc,
        "step_description": [
            f"Step 1: Locate the relevant section for '{desc}' in the generated PDF.",
            f"Step 2: Verify the expected {check_type} behavior for {target}."
        ],
        "expected_result": [
            expected_step_1,
            expected_step_2
        ]
    }


def _chunk_structured_steps(structured_steps: List[Dict], chunk_size: int) -> List[List[Dict]]:
    if chunk_size <= 0:
        return [structured_steps]
    return [structured_steps[i:i + chunk_size] for i in range(0, len(structured_steps), chunk_size)]


def _normalize_chunk_output_or_raise(chunk_steps: List[Dict], raw_parsed: Dict) -> List[Dict]:
    items = raw_parsed.get("steps", raw_parsed)
    if not isinstance(items, list):
        raise ValueError("Chunk output is not a list")
    if len(items) != len(chunk_steps):
        raise ValueError(f"Chunk step count mismatch: expected {len(chunk_steps)}, got {len(items)}")

    by_step_number = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Chunk item is not an object")
        step_num = item.get("source_step_number")
        if not isinstance(step_num, int):
            raise ValueError("Chunk item missing valid source_step_number")
        by_step_number[step_num] = item

    normalized = []
    for src in chunk_steps:
        src_num = int(src.get("step_number", 0))
        out = by_step_number.get(src_num)
        if not out:
            raise ValueError(f"Missing chunk output for source_step_number={src_num}")

        step_description = out.get("step_description", [])
        expected_result = out.get("expected_result", [])
        if not isinstance(step_description, list) or not step_description:
            raise ValueError("Invalid step_description array")
        if not isinstance(expected_result, list) or len(expected_result) != len(step_description):
            raise ValueError("expected_result array must match step_description length")

        normalized.append({
            "description": out.get("description", src.get("step_description", "")).strip(),
            "step_description": [str(s) for s in step_description],
            "expected_result": [str(s) for s in expected_result],
        })

    return normalized


async def _generate_middle_steps_chunk(
    chunk_index: int,
    chunk_steps: List[Dict],
    full_context: str,
    compressed_context: str,
) -> List[Dict]:
    chunk_payload = [
        {
            "step_number": s.get("step_number"),
            "step_description": s.get("step_description", ""),
            "check_type": s.get("check_type", ""),
            "target": s.get("target", ""),
            "location": s.get("location", ""),
            "expected_result": s.get("expected_result", ""),
        }
        for s in chunk_steps
    ]

    def _build_chunk_prompt(context_text: str) -> str:
        return f"""
You are generating MIDDLE test steps for a single test case.

Return JSON only in this format:
{{
  "steps": [
    {{
      "source_step_number": <int>,
      "description": "<string>",
      "step_description": ["Step 1: ...", "Step 2: ..."],
      "expected_result": ["Step 1: ...", "Step 2: ..."]
    }}
  ]
}}

Hard requirements:
1) Return EXACTLY {len(chunk_steps)} items.
2) Include one item for EACH source_step_number in this chunk, and preserve order.
3) Use description aligned to each source step_description.
4) expected_result array length must equal step_description array length.
5) Return only valid JSON (no markdown).

Chunk steps:
{json.dumps(chunk_payload, indent=2)}

Context:
{context_text}
"""

    prompt = _build_chunk_prompt(full_context)
    logger.info(
        "[LLM][CHUNK %s] prompt_chars=%s chunk_size=%s",
        chunk_index,
        len(prompt),
        len(chunk_steps),
    )

    try:
        raw_text = await invoke_llm(
            prompt,
            temperature=0.0,
            timeout_seconds=220,
            max_retries=1,
            event="dmss_generate_middle_chunk",
        )
    except httpx.ReadTimeout:
        logger.warning("[LLM][CHUNK %s] timeout on full context, retrying compressed.", chunk_index)
        fallback_prompt = _build_chunk_prompt(compressed_context)
        raw_text = await invoke_llm(
            fallback_prompt,
            temperature=0.0,
            timeout_seconds=240,
            max_retries=1,
            event="dmss_generate_middle_chunk_fallback",
        )

    try:
        parsed = json.loads(strip_markdown_fences(raw_text))
        return _normalize_chunk_output_or_raise(chunk_steps, parsed)
    except Exception as err:
        logger.warning(
            "[LLM][CHUNK %s] normalization failed: %s. Using deterministic chunk fallback.",
            chunk_index,
            err,
        )
        return [
            _build_deterministic_middle_step(src, int(src.get("step_number", i + 1)))
            for i, src in enumerate(chunk_steps)
        ]


async def extract_test_steps_from_docs(docs: List[Document]) -> Dict:
    """
    Takes raw template document chunks and extracts structured test steps.
    Returns a dict with total_steps count and structured steps list.
    PDF start step and End of test case step are excluded here -
    they are added automatically by gen_prompt_template_v2.
    """
    if not docs:
        return {"total_steps": 0, "steps": []}

    combined_content = "\n\n".join([doc.page_content for doc in docs])
    prompt = extract_steps_prompt.format(template_content=combined_content)

    try:
        response_text = await invoke_llm(prompt)

        content = strip_markdown_fences(response_text)
        parsed = json.loads(content)

        # ── Safety filter in case LLM still includes them ─────────────────
        noise_phrases = [
            "end of test case",
            "ensure the pdf is successfully generated"
        ]
        filtered_steps = [
            s for s in parsed.get("steps", [])
            if not any(noise in s.get("step_description", "").lower() for noise in noise_phrases)
        ]

        # ── Re-number steps after filtering ──────────────────────────────
        for i, step in enumerate(filtered_steps):
            step["step_number"] = i + 1

        parsed["steps"] = filtered_steps
        parsed["total_steps"] = len(filtered_steps)

        logger.info(f"[TEMPLATE] Extracted {parsed['total_steps']} middle steps "
                    f"(PDF start + End of test case will be added automatically)")
        return parsed

    except json.JSONDecodeError as e:
        logger.error(f"[TEMPLATE] Could not parse extracted steps: {e}")
        return {"total_steps": 0, "steps": []}
    except Exception as e:
        logger.error(f"[TEMPLATE] Failed to extract steps: {e}")
        return {"total_steps": 0, "steps": []}


def _normalize_grouped_test_cases(parsed: Dict) -> list[dict]:
    test_cases = parsed.get("test_cases", []) if isinstance(parsed, dict) else []
    if not isinstance(test_cases, list):
        return []

    normalized_cases = []
    noise_phrases = [
        "end of test case",
        "ensure the pdf is successfully generated",
    ]

    for case in test_cases:
        if not isinstance(case, dict):
            continue
        test_case_name = (case.get("test_case_name") or "").strip()
        if not test_case_name:
            continue

        steps = case.get("steps", [])
        if not isinstance(steps, list):
            continue

        filtered_steps = []
        for step in steps:
            if not isinstance(step, dict):
                continue
            step_desc = (step.get("step_description") or "").strip()
            if not step_desc:
                continue
            if any(noise in step_desc.lower() for noise in noise_phrases):
                continue
            filtered_steps.append({
                "step_number": len(filtered_steps) + 1,
                "step_description": step_desc,
                "check_type": (step.get("check_type") or "content").strip(),
                "target": (step.get("target") or "document content").strip(),
                "location": (step.get("location") or "all").strip(),
                "expected_result": (step.get("expected_result") or "").strip(),
            })

        if filtered_steps:
            normalized_cases.append({
                "test_case_name": test_case_name,
                "steps": filtered_steps,
            })

    return normalized_cases


async def extract_grouped_test_cases_from_template_content(template_content_parts: List[str]) -> list[dict]:
    if not template_content_parts:
        return []

    combined_content = "\n\n".join(template_content_parts)
    prompt = extract_grouped_test_cases_prompt.format(template_content=combined_content)

    try:
        response_text = await invoke_llm(prompt)
        parsed = json.loads(strip_markdown_fences(response_text))
        grouped_cases = _normalize_grouped_test_cases(parsed)
        logger.info("[TEMPLATE] Extracted %s grouped test cases from template", len(grouped_cases))
        for case in grouped_cases:
            logger.info(
                "[TEMPLATE] Grouped test case '%s' with %s steps",
                case.get("test_case_name", ""),
                len(case.get("steps", [])),
            )
        return grouped_cases
    except Exception as e:
        logger.warning(f"[TEMPLATE] Failed to extract grouped test cases: {e}")
        return []



batch_validation_prompt = PromptTemplate(
    input_variables=["steps_json", "letter_metadata"],
    template="""
    You are a test case validation agent. For EACH step below, decide if it is 
    applicable to the letter document based on its metadata.

    ### Steps (JSON array):
    {steps_json}

    ### Letter Document Metadata:
    {letter_metadata}

    Rules:
    - If the metadata clearly shows the element EXISTS → INCLUDE
    - If the metadata clearly shows the element does NOT exist → EXCLUDE
    - When in doubt → INCLUDE (better to over-test than under-test)

    Return a JSON array ONLY — one entry per step in the same order:
    [
        {{"step_number": 1, "decision": "INCLUDE", "reason": "..."}},
        {{"step_number": 2, "decision": "EXCLUDE", "reason": "..."}}
    ]
    Return only valid JSON, no markdown.
    """
)

async def validate_inconclusive_steps_batch(
    steps: List[Dict],
    letter_metadata: Dict
) -> List[tuple]:
    """Validate all inconclusive steps in a single LLM call instead of N calls."""
    if not steps:
        return []
    
    # ── Send only the flags/counts, NOT the full paragraphs/tables ───────
    trimmed_metadata = {
        "has_logo":        letter_metadata.get("has_logo", False),
        "has_qr_code":     letter_metadata.get("has_qr_code", False),
        "qr_code_status":  letter_metadata.get("qr_code_status", "unknown"),
        "image_count":     letter_metadata.get("image_count", 0),
        "images":          letter_metadata.get("images", []),
        "margins":         letter_metadata.get("margins", {}),
        "page_size":       letter_metadata.get("page_size", {}),
        "header":          letter_metadata.get("header", {}),
        "footer":          letter_metadata.get("footer", {}),
        "headings_count":  len(letter_metadata.get("headings", [])),
        "tables_count":    len(letter_metadata.get("tables", [])),
        "paragraphs_count": len(letter_metadata.get("paragraphs", [])),
        # First 3 headings for context — not all
        "headings_sample": letter_metadata.get("headings", [])[:3],
    }

    steps_payload = [
        {
            "step_number": s.get("step_number"),
            "step_description": s.get("step_description", ""),
            "check_type": s.get("check_type", ""),
            "target": s.get("target", ""),
            "location": s.get("location", "")
        }
        for s in steps
    ]
    prompt = batch_validation_prompt.format(
        steps_json=json.dumps(steps_payload, indent=2),
        letter_metadata=json.dumps(trimmed_metadata, indent=2)
    )
    try:
        response_text = await invoke_llm(prompt)
        parsed = json.loads(strip_markdown_fences(response_text))
        return [
            ("OVERRIDE" if r.get("decision", "INCLUDE").upper() == "EXCLUDE" else "CONFIRMED",
             r.get("reason", ""))
            for r in parsed
        ]
    except Exception as e:
        logger.warning(f"[AGENT BATCH] Failed: {e} — defaulting all steps to CONFIRMED")
        return [("CONFIRMED", "batch call failed") for _ in steps]

# Async function to generate a single test case
async def generate_single_test_case(
    test_case_name: str,
    test_case_template_names: list[str],
    letters_names: list[str],
    uploaded_notes: list[str],
    assistant_msg: list[str],
    test_case_components: list[dict],
    smartnote_id: str,
    affects_versions: str,
    created_by: str,
    epic_number: str,
    planned_executed_date: str,
    requirement_id: str,
    test_case_phase: str,
    test_case_status: str,
    test_case_type: str,
    component_info: dict | None = None,
    preloaded_template_content: list[str] | None = None,    # ← ADD
    preloaded_structured_steps: list[dict] | None = None,    # ← ADD
     preloaded_letter_metadata: dict | None = None,
         preloaded_letters_content: list[str] | None = None,    # ← ADD
    preloaded_notes_content: list[str] | None = None,      # ← ADD
) -> dict:
    """Generate a single test case asynchronously."""
    
    try:
        question = f"Create a test case for the following:\n- Test case name: {test_case_name}"

        letters_content = []
        uploaded_notes_content = []

        # ── Use preloaded template data if available ──────────────────────
        if preloaded_structured_steps is not None:
            test_case_templates_content = preloaded_template_content or []
            template_step_count = len(preloaded_structured_steps)
            structured_steps = list(preloaded_structured_steps)   # shallow copy
            letters_content = list(preloaded_letters_content or [])        # ← REPLACE
            uploaded_notes_content = list(preloaded_notes_content or [])   # ← REPLACE
        else:
            test_case_templates_content = []
            (template_step_count, structured_steps), _, _ = await asyncio.gather(
                retrieve_and_collect_async(test_case_template_names, test_case_templates_content, "test_case_template", question, smartnote_id),
                retrieve_and_collect_async(letters_names, letters_content, "letter", question, smartnote_id),
                retrieve_and_collect_async(uploaded_notes, uploaded_notes_content, "uploaded_notes", question, smartnote_id)
            )

        letter_metadata = preloaded_letter_metadata if preloaded_letter_metadata is not None else {}
        if not letter_metadata and letters_names:
            # fallback — fetch individually if not preloaded
            docx_letters = [n for n in letters_names if n.lower().endswith(".docx")]
            if docx_letters:
                meta_results = await asyncio.gather(*[
                    get_letter_metadata_async(name, smartnote_id)
                    for name in docx_letters
                ], return_exceptions=True)
                for result in meta_results:
                    if isinstance(result, dict) and result:
                        letter_metadata.update(result)

        # ── Temp debug - confirm what metadata actually contains ──────────
        logger.info(f"[METADATA DEBUG] has_logo={letter_metadata.get('has_logo')}, "
                    f"has_qr_code={letter_metadata.get('has_qr_code')}, "
                    f"qr_code_status={letter_metadata.get('qr_code_status', 'unknown')}, "
                    f"image_count={letter_metadata.get('image_count')}, "
                    f"header={letter_metadata.get('header')}, "
                    f"footer={letter_metadata.get('footer')}, "
                    f"paragraphs_count={len(letter_metadata.get('paragraphs', []))}, "
                    f"headings_count={len(letter_metadata.get('headings', []))}, "
                    f"tables_count={len(letter_metadata.get('tables', []))}")

        # ── Log step match summary with metadata validation ───────────────
        t_val = time.monotonic()
        logger.info(f"[STEPS] '{test_case_name}': {len(structured_steps)} middle steps to validate "
                    f"(+2 for PDF start and End of test case = {len(structured_steps) + 2} total)")

        validated_steps = []
        inconclusive_tasks = []
        inconclusive_indices = []

        # ── Pass 1: sync pre-filter ───────────────────────────────────────
        for idx, step in enumerate(structured_steps):
            status, result = validate_step_against_metadata(step, letter_metadata)

            if status == "CONFIRMED":
                validated_steps.append((idx, step, "CONFIRMED"))
                logger.info(f"  Step {step.get('step_number'):>2}: [{step.get('check_type', 'unknown'):<10}] "
                            f"{step.get('step_description', '')[:55]}... → CONFIRMED")

            elif status == "OVERRIDE":
                logger.info(f"  Step {step.get('step_number'):>2}: [{step.get('check_type', 'unknown'):<10}] "
                            f"{step.get('step_description', '')[:55]}... → OVERRIDE (dropped)")

            elif status == "UNVERIFIED":
                logger.warning(f"  Step {step.get('step_number'):>2}: QR-specific step omitted because QR presence is unverified")

            elif status == "INCONCLUSIVE":
                inconclusive_tasks.append(step)
                inconclusive_indices.append(idx)
                logger.info(f"  Step {step.get('step_number'):>2}: [{step.get('check_type', 'unknown'):<10}] "
                            f"{step.get('step_description', '')[:55]}... → INCONCLUSIVE (sending to LLM agent)")

        # ── Pass 2: LLM agent for inconclusive steps ──────────────────────
        if inconclusive_tasks:
            logger.info(f"[AGENT] Sending {len(inconclusive_tasks)} inconclusive steps to LLM (batched)...")
            agent_results = await validate_inconclusive_steps_batch(inconclusive_tasks, letter_metadata)

            for orig_idx, step, agent_result in zip(inconclusive_indices, inconclusive_tasks, agent_results):
                if isinstance(agent_result, Exception):
                    logger.warning(f"[AGENT] Exception for '{step.get('step_description', '')[:50]}' - defaulting to CONFIRMED")
                    validated_steps.append((orig_idx, step, "CONFIRMED"))
                else:
                    agent_status, agent_reason = agent_result
                    validated_steps.append((orig_idx, step, agent_status))
                    logger.info(f"  [AGENT] '{step.get('step_description', '')[:50]}...' "
                                f"→ {agent_status}: {agent_reason}")

        # ── Pass 3: build final validated steps list ──────────────────────
        validated_steps.sort(key=lambda x: x[0])  # restore original order
        structured_steps = []
        for _, step, status in validated_steps:
            if status == "CONFIRMED":
                structured_steps.append(step)
            # OVERRIDE → dropped silently

        val_duration = time.monotonic() - t_val
        logger.info(f"[TIMING] Phase 3 - Step validation for '{test_case_name}' completed in {val_duration:.2f}s: "
                    f"{len(structured_steps)} middle steps kept (+2 fixed = {len(structured_steps) + 2} total)")
        
        # ── Filter steps by test case name scope ─────────────────────────
        structured_steps = await filter_steps_by_test_case_scope(test_case_name, structured_steps)

        logger.info(f"[STEPS] After scope filtering for '{test_case_name}': "
                    f"{len(structured_steps)} steps "
                    f"(+2 PDF start + End of test case = {len(structured_steps) + 2} total)")
        # Keep generation logic the same; only reduce timeout risk by removing
        # duplicated structured steps from context (they are already passed separately).
        context = _build_generation_context(
            test_case_templates_content=test_case_templates_content,
            letters_content=letters_content,
            assistant_msg=assistant_msg,
            uploaded_notes_content=uploaded_notes_content,
            letter_metadata=letter_metadata,
            compressed=False,
        )

        comp_info = component_info or next(
            (comp for comp in test_case_components if comp.get("test_case_name", "").strip() == test_case_name),
            {}
        )

        compressed_context = _build_generation_context(
            test_case_templates_content=test_case_templates_content,
            letters_content=letters_content,
            assistant_msg=assistant_msg,
            uploaded_notes_content=uploaded_notes_content,
            letter_metadata=letter_metadata,
            compressed=True,
        )

        chunked_steps = _chunk_structured_steps(structured_steps, MIDDLE_STEP_CHUNK_SIZE)
        total_chunks = len(chunked_steps)
        logger.info(
            f"[TIMING] Phase 4 - Starting parallel step generation: test_case='{test_case_name}', "
            f"middle_steps={len(structured_steps)}, chunks={total_chunks} (size={MIDDLE_STEP_CHUNK_SIZE}, concurrency={MIDDLE_STEP_CONCURRENCY}), "
            f"context_chars={len(context)}"
        )

        llm_started_at = time.monotonic()
        semaphore = asyncio.Semaphore(MIDDLE_STEP_CONCURRENCY)

        async def _run_chunk(idx: int, chunk: List[Dict]):
            async with semaphore:
                t_chunk_start = time.monotonic()
                logger.info(
                    f"[LLM][CHUNK {idx}/{total_chunks}] Started generating {len(chunk)} steps for '{test_case_name}'..."
                )
                result = await _generate_middle_steps_chunk(
                    chunk_index=idx,
                    chunk_steps=chunk,
                    full_context=context,
                    compressed_context=compressed_context,
                )
                chunk_elapsed = time.monotonic() - t_chunk_start
                logger.info(
                    f"[LLM][CHUNK {idx}/{total_chunks}] Completed in {chunk_elapsed:.2f}s ({len(result)} steps)"
                )
                return idx, result

        chunk_results = await asyncio.gather(*[
            _run_chunk(i, chunk)
            for i, chunk in enumerate(chunked_steps, start=1)
        ])
        chunk_results.sort(key=lambda x: x[0])

        middle_steps = []
        for _, steps_batch in chunk_results:
            middle_steps.extend(steps_batch)

        parsed_json = {
            "test_case_name": test_case_name,
            "steps": [_fixed_start_step(), *middle_steps, _fixed_end_step()],
        }

        total_gen_time = time.monotonic() - llm_started_at
        logger.info(
            f"[TIMING] Phase 4 - Parallel generation completed for '{test_case_name}' in {total_gen_time:.2f}s "
            f"({len(middle_steps)} middle steps + 2 fixed = {len(parsed_json['steps'])} total steps)"
        )

        expected_total_steps = len(structured_steps) + 2
        actual_total_steps = len(parsed_json.get("steps", []))
        if actual_total_steps != expected_total_steps:
            logger.warning(
                "[LLM] Final deterministic count mismatch for '%s': expected=%s actual=%s. Falling back to full deterministic build.",
                test_case_name,
                expected_total_steps,
                actual_total_steps,
            )
            parsed_json = {
                "test_case_name": test_case_name,
                "steps": _build_deterministic_steps_from_structured(structured_steps),
            }

        parsed_json["component"] = comp_info.get("component", "")
        parsed_json["test_case_priority"] = comp_info.get("test_case_priority", "")

        logger.info(f"[DONE] Generated '{test_case_name}' with {len(parsed_json.get('steps', []))} steps")
        return parsed_json

    except Exception as e:
        logger.error(f"[ERROR] generate_single_test_case failed for '{test_case_name}': {e}", exc_info=True)
        return None


def _normalize_test_case_names(
    test_cases_names: list[str],
    test_case_components: list[dict],
) -> list[str]:
    """
    Build the final test case list for fan-out generation.
    Priority:
    1) Explicit test_cases_names from request
    2) Fallback to test_case_components[].test_case_name
    """
    raw_names = [name for name in (test_cases_names or []) if isinstance(name, str)]

    if not raw_names:
        raw_names = [
            comp.get("test_case_name", "")
            for comp in (test_case_components or [])
            if isinstance(comp, dict)
        ]

    normalized = []
    seen = set()
    for name in raw_names:
        cleaned = (name or "").strip()
        if not cleaned:
            continue
        dedupe_key = cleaned.lower()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        normalized.append(cleaned)

    return normalized


def _build_template_driven_test_case_runs(
    grouped_test_cases: list[dict],
    test_case_components: list[dict],
    request_test_case_names: list[str],
) -> list[dict]:
    runs = []
    components = test_case_components or []
    requested_test_case_name = request_test_case_names[0] if len(request_test_case_names) == 1 else ""
    
    # Find the first component with non-empty values to use as template for remaining cases
    template_component = None
    for comp in components:
        if isinstance(comp, dict) and (comp.get("component", "").strip() or comp.get("test_case_priority", "").strip()):
            template_component = comp
            break
    
    for idx, case in enumerate(grouped_test_cases):
        # Get component info by index, or fall back to template component if available
        if idx < len(components) and isinstance(components[idx], dict):
            component_info = components[idx]
        elif template_component:
            component_info = {
                "component": template_component.get("component", ""),
                "test_case_priority": template_component.get("test_case_priority", ""),
            }
        else:
            component_info = {}
        
        runs.append({
            "test_case_name": requested_test_case_name or case.get("test_case_name", "").strip(),
            "steps": list(case.get("steps", [])),
            "component_info": component_info,
        })
    return [run for run in runs if run.get("test_case_name")]


# Main function for generating test cases (now async)
async def rag_azure_pipeline_async(
    smartnote_id: str,
    letters_names: list[str],
    test_case_template_names: list[str],
    uploaded_notes: list[str],
    messages: list[dict],
    affects_versions: str,
    created_by: str,
    epic_number: str,
    planned_executed_date: str,
    requirement_id: str,
    test_case_components: list[dict],
    test_cases_names: list[str],
    test_case_phase: str,
    test_case_status: str,
    test_case_type: str,
    is_workflow: bool
):
    
    pipeline_start_time = time.monotonic()
    assistant_msg = [msg.content for msg in messages if msg.role == "assistant"]
    request_test_case_names = _normalize_test_case_names(test_cases_names, test_case_components)

    logger.info(
        f"\n{'='*70}\n[PIPELINE START] smartnote_id='{smartnote_id}' | letters={letters_names} | "
        f"templates={test_case_template_names} | requested_test_cases={request_test_case_names}\n{'='*70}"
    )

    if not is_workflow:
        return {
            "error": "Sorry, something went wrong! Please contact system admin for support.",
            "test_case_content": []
        }

    # ── Fetch letter metadata ONCE, shared across all test cases ─────────
    shared_letter_metadata = {}
    if letters_names:
        docx_letters = [n for n in letters_names if n.lower().endswith(".docx")]
        if docx_letters:
            t_meta = time.monotonic()
            meta_results = await asyncio.gather(*[
                get_letter_metadata_async(name, smartnote_id)
                for name in docx_letters
            ], return_exceptions=True)
            for result in meta_results:
                if isinstance(result, dict) and result:
                    shared_letter_metadata.update(result)
            logger.info(f"[TIMING] Pre-fetched letter metadata for {len(docx_letters)} letter(s) in {time.monotonic() - t_meta:.2f}s")

    # ── Phase 1: Retrieve all documents in parallel ────────────
    t_retrieval = time.monotonic()
    shared_template_content = []
    shared_letters_content = []
    shared_notes_content = []

    await asyncio.gather(
        retrieve_and_collect_async(
            test_case_template_names, shared_template_content, "test_case_template",
            "Extract all test steps from template", smartnote_id, extract_steps=False
        ),
        retrieve_and_collect_async(
            letters_names, shared_letters_content, "letter",
            "Extract letter content", smartnote_id
        ),
        retrieve_and_collect_async(
            uploaded_notes, shared_notes_content, "uploaded_notes",
            "Extract uploaded notes content", smartnote_id
        ),
    )
    retrieval_elapsed = time.monotonic() - t_retrieval
    logger.info(
        f"[TIMING] Phase 1 - Retrieval completed in {retrieval_elapsed:.2f}s: "
        f"{len(shared_letters_content)} letter chunks, {len(shared_template_content)} template chunks, {len(shared_notes_content)} note chunks"
    )

    # ── Phase 2: Extract template test cases & steps (single LLM call) ────────────
    t_extract = time.monotonic()
    grouped_template_test_cases = await extract_grouped_test_cases_from_template_content(shared_template_content)
    extract_elapsed = time.monotonic() - t_extract
    logger.info(
        f"[TIMING] Phase 2 - Template extraction completed in {extract_elapsed:.2f}s: "
        f"found {len(grouped_template_test_cases)} test case group(s)"
    )

    shared_structured_steps = []
    if grouped_template_test_cases:
        test_case_runs = _build_template_driven_test_case_runs(
            grouped_template_test_cases,
            test_case_components,
            request_test_case_names,
        )
        logger.info(
            f"[PIPELINE] Built {len(test_case_runs)} template-derived test case run(s): "
            f"{[r['test_case_name'] for r in test_case_runs]}"
        )
    else:
        # Fallback: if grouped extraction returned empty, try extracting flat steps
        if shared_template_content:
            logger.info("[PIPELINE] Grouped extraction returned 0 cases, trying flat step extraction fallback...")
            combined_content = "\n\n".join(shared_template_content)
            fallback_prompt = extract_steps_prompt.format(template_content=combined_content)
            try:
                raw_resp = await invoke_llm(fallback_prompt)
                parsed_fallback = json.loads(strip_markdown_fences(raw_resp))
                shared_structured_steps = parsed_fallback.get("steps", [])
            except Exception as e:
                logger.warning(f"[PIPELINE] Flat step extraction fallback failed: {e}")

        if not request_test_case_names and not shared_structured_steps:
            logger.warning("[PIPELINE] No valid test case names found and template extraction returned none")
            return {
                "error": "No valid test cases were found in request or template.",
                "test_case_content": []
            }
        
        # Find first component with non-empty values to use as fallback for remaining cases
        fallback_component = None
        for comp in (test_case_components or []):
            if isinstance(comp, dict) and (comp.get("component", "").strip() or comp.get("test_case_priority", "").strip()):
                fallback_component = comp
                break
        
        effective_names = request_test_case_names or ["E2E Validation"]
        test_case_runs = [
            {
                "test_case_name": test_case_name,
                "steps": shared_structured_steps,
                "component_info": next(
                    (comp for comp in (test_case_components or []) if comp.get("test_case_name", "").strip() == test_case_name),
                    {
                        "component": fallback_component.get("component", "") if fallback_component else "",
                        "test_case_priority": fallback_component.get("test_case_priority", "") if fallback_component else "",
                    }
                ),
            }
            for test_case_name in effective_names
        ]
        logger.info(
            f"[PIPELINE] Falling back to request-derived test cases for generation ({len(test_case_runs)} runs)"
        )

    # ── Phase 4: Create tasks for all test cases to run concurrently ────────────
    tasks = [
        generate_single_test_case(
            test_case_name=run["test_case_name"],
            test_case_template_names=test_case_template_names,
            letters_names=letters_names,
            uploaded_notes=uploaded_notes,
            assistant_msg=assistant_msg,
            test_case_components=test_case_components,
            smartnote_id=smartnote_id,
            affects_versions=affects_versions,
            created_by=created_by,
            epic_number=epic_number,
            planned_executed_date=planned_executed_date,
            requirement_id=requirement_id,
            test_case_phase=test_case_phase,
            test_case_status=test_case_status,
            test_case_type=test_case_type,
            component_info=run.get("component_info") or {},
            preloaded_template_content=shared_template_content,
            preloaded_structured_steps=run.get("steps", []),
            preloaded_letter_metadata=shared_letter_metadata,
            preloaded_letters_content=shared_letters_content,
            preloaded_notes_content=shared_notes_content,
        )
        for run in test_case_runs
    ]

    # Execute all test case generations concurrently
    all_tables = await asyncio.gather(*tasks, return_exceptions=True)
    
    # Filter out None values and exceptions
    all_tables = [result for result in all_tables if result is not None and not isinstance(result, Exception)]

    total_pipeline_time = time.monotonic() - pipeline_start_time
    logger.info(
        f"\n{'='*70}\n[PIPELINE SUMMARY] Completed in {total_pipeline_time:.2f}s | "
        f"Requested={len(test_case_runs)} | Produced={len(all_tables)} | "
        f"Steps={[len(tc.get('steps', [])) for tc in all_tables]}\n{'='*70}"
    )

    if all_tables:
        return { "test_case_content": all_tables }
    else:
        return {
            "error": "No relevant test cases could be generated.",
            "test_case_content": []
        }

    if all_tables:
        return { "test_case_content": all_tables }
    else:
        return {
            "error": "No relevant test cases could be generated.",
            "test_case_content": []
        }


# Synchronous wrapper for backward compatibility
def rag_azure_pipeline(
    smartnote_id: str,
    letters_names: list[str],
    test_case_template_names: list[str],
    uploaded_notes: list[str],
    messages: list[dict],
    affects_versions: str,
    created_by: str,
    epic_number: str,
    planned_executed_date: str,
    requirement_id: str,
    test_case_components: list[dict],
    test_cases_names: list[str],
    test_case_phase: str,
    test_case_status: str,
    test_case_type: str,
    is_workflow: bool
):
    """Synchronous wrapper that runs the async pipeline."""
    try:
        # Check if there's already a running event loop
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No event loop running, safe to use asyncio.run()
        return asyncio.run(
            rag_azure_pipeline_async(
                smartnote_id=smartnote_id,
                letters_names=letters_names,
                test_case_template_names=test_case_template_names,
                uploaded_notes=uploaded_notes,
                messages=messages,
                affects_versions=affects_versions,
                created_by=created_by,
                epic_number=epic_number,
                planned_executed_date=planned_executed_date,
                requirement_id=requirement_id,
                test_case_components=test_case_components,
                test_cases_names=test_cases_names,
                test_case_phase=test_case_phase,
                test_case_status=test_case_status,
                test_case_type=test_case_type,
                is_workflow=is_workflow
            )
        )
    else:
        # Event loop is already running, create a task
        import nest_asyncio
        nest_asyncio.apply()
        return asyncio.run(
            rag_azure_pipeline_async(
                smartnote_id=smartnote_id,
                letters_names=letters_names,
                test_case_template_names=test_case_template_names,
                uploaded_notes=uploaded_notes,
                messages=messages,
                affects_versions=affects_versions,
                created_by=created_by,
                epic_number=epic_number,
                planned_executed_date=planned_executed_date,
                requirement_id=requirement_id,
                test_case_components=test_case_components,
                test_cases_names=test_cases_names,
                test_case_phase=test_case_phase,
                test_case_status=test_case_status,
                test_case_type=test_case_type,
                is_workflow=is_workflow
            )
        )

# ── NEW SIMPLIFIED PROMPT v2 ──────────────────────────────────────────────────
gen_prompt_template_v2 = PromptTemplate(
    input_variables=["test_case_name", "structured_steps", "context"],
    template="""
    ...existing code...
    ### Expected Output Format:
    {{
        "test_case_name": "<name>",
        "steps": [
            {{
                "description": "<step description>",
                "step_description": [
                    "Step 1: <sub-step a>",
                    "Step 2: <sub-step b>",
                    "Step 3: <sub-step c>"
                ],
                "expected_result": [
                    "Step 1: <expected result for sub-step a>",
                    "Step 2: <expected result for sub-step b>",
                    "Step 3: <expected result for sub-step c>"
                ]
            }}
        ]
    }}

    ---
    ### Instructions:

    - The FIRST step must ALWAYS be exactly:
        {{
            "description": "Ensure the PDF is successfully generated and viewable",
            "step_description": [
                "Step 1: Generate the PDF from the document.",
                "Step 2: Open the PDF to confirm it is viewable and free of errors."
            ],
            "expected_result": [
                "Step 1: PDF is generated successfully.",
                "Step 2: PDF is viewable and free of errors."
            ]
        }}

    - Then generate one step for EACH extracted test step above in order
    - Use the exact "step_description" from the extracted steps as description in output
    - Expand each step into detailed sub-steps in "step_description" based on the available context and content
      (use as many sub-steps as needed to fully cover the step — minimum 2, no hard maximum)
    - **IMPORTANT**: expected_result must be an array with the SAME number of items as step_description
    - Each expected_result item must start with "Step X: " matching the step number

    - The LAST step must ALWAYS be exactly:
        {{
            "description": "End of test case.",
            "step_description": [
                "Step 1: Review all test steps for completion.",
                "Step 2: Document any discrepancies or issues found and conclude the test case."
            ],
            "expected_result": [
                "Step 1: All test steps are reviewed and completed.",
                "Step 2: Discrepancies are documented and the test case is concluded."
            ]
        }}
    - Return only valid JSON, no markdown, no explanation

    ---
    ### Test Case Name:
    {test_case_name}

    ---
    ### Context (Letter Content + Template + Formatting Metadata):
    {context}

    ---
    """
)

def extract_docx_metadata(
    docx_file: DocxDocument,
    document_name: str,
    smartnote_id: str,
    document_type: str,
    docx_bytes: Optional[bytes] = None,
) -> Dict:
    """
    Pure extraction of formatting metadata from a parsed DocxDocument.
    Called from process_documents.py at upload time.
    No Azure calls - fully synchronous.
    """
    from lxml import etree
    from docx.shared import Emu

    metadata = {
        "document_name":  document_name,
        "smartnote_id":   smartnote_id,
        "document_type":  document_type,
        "has_logo":       False,
        "has_qr_code":    False,
        "qr_code_status": "unknown",
        "image_count":    0,
        "margins":        {},
        "page_size":      {},
        "header":         {"text": "", "has_image": False},
        "footer":         {"text": "", "has_image": False, "has_page_number": False},
        "headings":       [],
        "paragraphs":     [],
        "tables":         [],
        "images":         []          # ← NEW: detailed image info for debugging
    }

    # ── Namespace map for XML queries ─────────────────────────────────────
    nsmap = {
        'a':   'http://schemas.openxmlformats.org/drawingml/2006/main',
        'r':   'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
        'wp':  'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing',
        'w':   'http://schemas.openxmlformats.org/wordprocessingml/2006/main',
        'pic': 'http://schemas.openxmlformats.org/drawingml/2006/picture',
        'rel': 'http://schemas.openxmlformats.org/package/2006/relationships',
    }

    def _extract_image_info(element, location: str, part) -> list:
        """
        Extract detailed info for each image found in an XML element.
        Returns list of dicts with size, alt text, location, and classification hints.
        """
        images = []

        # Find all drawing elements (inline + anchored)
        for drawing in element.findall('.//w:drawing', nsmap):
            blip = drawing.find('.//a:blip', nsmap)
            if blip is None:
                continue

            img_info = {
                "location": location,
                "alt_text": "",
                "description": "",
                "width_inches": None,
                "height_inches": None,
                "is_inline": False,
                "is_anchor": False,
                "classification": "unknown",
                "image_filename": ""
            }

            # Check if inline or anchored
            inline = drawing.find('.//wp:inline', nsmap)
            anchor = drawing.find('.//wp:anchor', nsmap)
            container = inline if inline is not None else anchor
            img_info["is_inline"] = inline is not None
            img_info["is_anchor"] = anchor is not None

            if container is not None:
                # Get dimensions (in EMUs → inches)
                extent = container.find('.//wp:extent', nsmap)
                if extent is None:
                    extent = container.find('wp:extent', nsmap)
                if extent is not None:
                    cx = int(extent.get('cx', 0))
                    cy = int(extent.get('cy', 0))
                    if cx > 0:
                        img_info["width_inches"] = round(Emu(cx).inches, 2)
                    if cy > 0:
                        img_info["height_inches"] = round(Emu(cy).inches, 2)

                # Get alt text / description from docPr
                doc_pr = container.find('.//wp:docPr', nsmap)
                if doc_pr is not None:
                    img_info["alt_text"] = doc_pr.get('title', '') or ''
                    img_info["description"] = doc_pr.get('descr', '') or ''

            # Get the image filename from relationships
            embed_id = blip.get(f'{{{nsmap["r"]}}}embed', '')
            if embed_id and part is not None:
                try:
                    rel = part.rels.get(embed_id)
                    if rel:
                        img_info["image_filename"] = rel.target_ref or ''
                except Exception:
                    pass

            # ── Classify the image ────────────────────────────────────────
            img_info["classification"] = _classify_image(img_info)
            images.append(img_info)

        return images

    def _classify_image(img_info: dict) -> str:
        """
        Classify an image as 'logo', 'qr_code', or 'other' based on
        its properties: size, alt text, filename, location, aspect ratio.
        """
        alt_text = (img_info.get("alt_text", "") + " " + img_info.get("description", "")).lower()
        filename = img_info.get("image_filename", "").lower()
        location = img_info.get("location", "").lower()
        w = img_info.get("width_inches") or 0
        h = img_info.get("height_inches") or 0

        # ── Logo detection ────────────────────────────────────────────────
        logo_keywords = ["logo", "brand", "kp logo", "kaiser", "company logo", "letterhead"]
        if any(kw in alt_text for kw in logo_keywords):
            return "logo"
        if any(kw in filename for kw in logo_keywords):
            return "logo"

        # Images in header are almost always logos
        if location == "header":
            return "logo"

        # Wide banner-like images at the top could be logos
        if w > 0 and h > 0:
            aspect_ratio = w / h if h > 0 else 0
            # Wide and short (banner/logo shape) — aspect ratio > 2:1
            if aspect_ratio > 2.0 and h < 1.5:
                return "logo"

        # ── Default ───────────────────────────────────────────────────────
        return "other"

    # ── Page margins & size ───────────────────────────────────────────────
    section = docx_file.sections[0]
    metadata["margins"] = {
        "top":    f"{section.top_margin.inches:.2f}in"    if section.top_margin    else "unknown",
        "bottom": f"{section.bottom_margin.inches:.2f}in" if section.bottom_margin else "unknown",
        "left":   f"{section.left_margin.inches:.2f}in"   if section.left_margin   else "unknown",
        "right":  f"{section.right_margin.inches:.2f}in"  if section.right_margin  else "unknown"
    }
    metadata["page_size"] = {
        "width":  f"{section.page_width.inches:.2f}in"  if section.page_width  else "unknown",
        "height": f"{section.page_height.inches:.2f}in" if section.page_height else "unknown"
    }

    # ── Collect ALL images from all parts ─────────────────────────────────
    all_images = []

    # Header images
    for sec in docx_file.sections:
        header = sec.header
        if header:
            header_texts = [p.text for p in header.paragraphs if p.text.strip()]
            if header_texts:
                metadata["header"]["text"] = " | ".join(header_texts)

            header_images = _extract_image_info(header._element, "header", header.part)
            all_images.extend(header_images)
            if header_images:
                metadata["header"]["has_image"] = True

    # Footer images
    for sec in docx_file.sections:
        footer = sec.footer
        if footer:
            footer_texts = [p.text for p in footer.paragraphs if p.text.strip()]
            if footer_texts:
                metadata["footer"]["text"] = " | ".join(footer_texts)

            if "PAGE" in footer._element.xml or "fldChar" in footer._element.xml:
                metadata["footer"]["has_page_number"] = True

            footer_images = _extract_image_info(footer._element, "footer", footer.part)
            all_images.extend(footer_images)
            if footer_images:
                metadata["footer"]["has_image"] = True

    # Body images
    body_images = _extract_image_info(docx_file.element, "body", docx_file.part)
    all_images.extend(body_images)

    # ── Classify and set flags ────────────────────────────────────────────
    metadata["image_count"] = len(all_images)
    metadata["images"] = [
        {
            "location": img["location"],
            "classification": img["classification"],
            "alt_text": img["alt_text"],
            "description": img["description"],
            "width_inches": img["width_inches"],
            "height_inches": img["height_inches"],
            "image_filename": img["image_filename"]
        }
        for img in all_images
    ]

    for img in all_images:
        if img["classification"] == "logo":
            metadata["has_logo"] = True

    qr_scan = scan_docx_for_qr(docx_bytes or b"")
    metadata.update(qr_scan)
    metadata["has_qr_code"] = qr_scan["qr_code_status"] == "present"

    logger.info(f"[METADATA] Image classification results:")
    for img in all_images:
        logger.info(f"  - {img['classification']}: location={img['location']}, "
                    f"size={img['width_inches']}x{img['height_inches']}in, "
                    f"alt='{img['alt_text']}', file='{img['image_filename']}'")

    # ── Paragraphs & headings ─────────────────────────────────────────────
    for para in docx_file.paragraphs:
        if not para.text.strip():
            continue
        is_heading = para.style.name.startswith("Heading")
        para_info = {
            "text":       para.text.strip(),
            "style":      para.style.name,
            "is_heading": is_heading,
            "alignment":  str(para.alignment) if para.alignment else "left",
            "runs": [
                {
                    "text":      run.text,
                    "bold":      run.bold or False,
                    "italic":    run.italic or False,
                    "underline": run.underline or False,
                    "font_name": run.font.name or "unknown",
                    "font_size": run.font.size.pt if run.font.size else None
                }
                for run in para.runs if run.text.strip()
            ]
        }
        if is_heading:
            metadata["headings"].append(para_info)
        else:
            metadata["paragraphs"].append(para_info)

    # ── Tables ────────────────────────────────────────────────────────────
    for idx, table in enumerate(docx_file.tables):
        metadata["tables"].append({
            "table_index": idx,
            "rows": [[cell.text.strip() for cell in row.cells] for row in table.rows]
        })

    logger.info(f"[METADATA] Extracted: logo={metadata['has_logo']}, "
                f"qr_code={metadata['qr_code_status']}, "
                f"qr_code_scan_error={metadata.get('qr_code_scan_error')}, "
                f"qr_scan_pages={metadata.get('qr_code_scan_pages')}, "
                f"qr_candidate_pages={metadata.get('qr_code_candidate_pages')}, "
                f"images={metadata['image_count']}, "
                f"paragraphs={len(metadata['paragraphs'])}, "
                f"headings={len(metadata['headings'])}, "
                f"tables={len(metadata['tables'])}, "
                f"margins={metadata['margins']}")

    return metadata

async def get_letter_metadata_async(
    document_name: str,
    smartnote_id: str,
) -> Dict:
    """
    Retrieves metadata from dmss_metadata index by document_name + smartnote_id.
    Called during test case generation in generate_single_test_case().
    """
    filter_expr = f"document_name eq '{document_name}' and smartnote_id eq '{smartnote_id}'"

    try:
        async with AsyncSearchClient(
            endpoint=search_endpoint,
            index_name=metadata_index,
            credential=AzureKeyCredential(search_key)
        ) as search_client:
            results = await search_client.search(
                search_text="*",
                filter=filter_expr,
                top=1,
                select=["metadata_content", "document_name", "smartnote_id"]
            )

            async for result in results:
                raw = result.get("metadata_content", "{}")
                metadata = json.loads(raw)
                log_metadata = logger.warning if metadata.get("qr_code_status", "unknown") == "unknown" else logger.info
                log_metadata(
                    "[METADATA] Found cached metadata for '%s': qr_code=%s "
                    "qr_code_scan_error=%s qr_scan_pages=%s qr_candidate_pages=%s",
                    document_name, metadata.get("qr_code_status", "unknown"),
                    metadata.get("qr_code_scan_error", "diagnostics_unavailable_reindex_document"),
                    metadata.get("qr_code_scan_pages"), metadata.get("qr_code_candidate_pages"),
                )
                return metadata

        logger.warning(f"[METADATA] No metadata found in index for '{document_name}'")
        return {}

    except Exception as e:
        logger.error(f"[METADATA] Failed to retrieve metadata for '{document_name}': {e}")
        return {}


# ── LLM agent prompt for inconclusive steps ───────────────────────────────────
step_validation_prompt = PromptTemplate(
    input_variables=["step_description", "check_type", "target", "location", "letter_metadata"],
    template="""
    You are a test case validation agent. Your job is to decide if a test step 
    is applicable to a letter document based on its extracted metadata.

    ---
    ### Test Step:
    - step_description: {step_description}
    - check_type: {check_type}
    - target: {target}
    - location: {location}

    ---
    ### Letter Document Metadata:
    {letter_metadata}

    ---
    ### Your Task:
    Based ONLY on the metadata above, decide if this test step is applicable to this document.

    Rules:
    - If the metadata clearly shows the element exists → INCLUDE
    - If the metadata clearly shows the element does NOT exist → EXCLUDE
    - If you cannot reasonably determine from metadata alone → INCLUDE
      (when in doubt, include the step - it's better to over-test than under-test)

    Return a JSON object ONLY:
    {{
        "decision": "INCLUDE" or "EXCLUDE",
        "reason": "<one sentence explanation>"
    }}

    Return only valid JSON, no markdown, no explanation.
    """
)

def _extract_specific_content_keywords(step_desc: str, step_target: str) -> list[str]:
    """
    Extract specific content references from step description and target
    that should be verifiable against actual letter text.
    
    Returns a list of lowercase keywords that must exist in the letter.
    Returns empty list if step is generic (no specific content referenced).
    """
    import re

    # Known specific content identifiers — document section names, form names, letter types
    specific_patterns = [
        r'\b(catlar)\b',
        r'\b(eob)\b',
        r'\b(cob)\b',
        r'\b(hipaa)\b',
        r'\b(noa)\b',
        r'\b(cobra)\b',
        r'\b(appeal)\b',
        r'\b(grievance)\b',
        r'\b(denial)\b',
        r'\b(authorization)\b',
    ]

    keywords = set()
    combined = f"{step_desc} {step_target}".lower()

    for pattern in specific_patterns:
        matches = re.findall(pattern, combined, re.IGNORECASE)
        keywords.update(m.lower() for m in matches)

    # Also extract ALL-CAPS words (3+ chars) as likely acronyms/proper nouns
    # from the ORIGINAL (non-lowered) text
    original_combined = f"{step_desc} {step_target}"
    caps_words = re.findall(r'\b([A-Z]{3,})\b', original_combined)

    # Exclude generic technical terms that don't refer to specific letter content
    generic_caps = {
        "PDF", "HTML", "URL", "XML", "JSON", "API", "CSS",  # tech formats
        "QR", "KP",                                           # already handled by image check_type
        "AND", "THE", "FOR", "NOT", "ALL",                   # common English
        "EOB", "COB",                                         # already in specific_patterns
    }
    for word in caps_words:
        if word not in generic_caps:
            keywords.add(word.lower())

    return list(keywords)


def validate_step_against_metadata(step: Dict, letter_metadata: Dict) -> tuple[str, str]: 
    """
    SYNC pre-filter only - handles the clear-cut cases.
    Inconclusive cases return "INCONCLUSIVE" to trigger LLM agent call.
    """

    check_type        = step.get("check_type", "")
    template_expected = step.get("expected_result", "")
    step_desc         = step.get("step_description", "").lower()

    if "qr" in step_desc or "barcode" in step_desc:
        qr_status = letter_metadata.get("qr_code_status", "unknown") if letter_metadata else "unknown"
        if qr_status == "present":
            return "CONFIRMED", template_expected
        if qr_status == "absent":
            return "OVERRIDE", "QR code not detected in rendered pages. Step not applicable."
        return "UNVERIFIED", "QR code presence could not be verified; omit automated QR-specific checks."

    # ── No metadata available ─────────────────────────────────────────────
    if not letter_metadata:
        return "INCONCLUSIVE", template_expected

    # ── image ─────────────────────────────────────────────────────────────
    if check_type == "image":
        has_logo    = letter_metadata.get("has_logo", False)
        image_count = letter_metadata.get("image_count", 0)
        if "logo" in step_desc or "kp logo" in step_desc:
            if not has_logo:
                return "OVERRIDE", "KP logo NOT present (has_logo=False). Step not applicable."
            return "CONFIRMED", template_expected

        if image_count == 0:
            return "OVERRIDE", "No images found (image_count=0). Step not applicable."
        return "CONFIRMED", template_expected

    # ── margin ────────────────────────────────────────────────────────────
    if check_type == "margin":
        if letter_metadata.get("margins"):
            return "CONFIRMED", template_expected
        return "INCONCLUSIVE", template_expected

    # ── header ────────────────────────────────────────────────────────────
    if check_type == "header":
        header = letter_metadata.get("header", {})
        if header.get("text") or header.get("has_image"):
            return "CONFIRMED", template_expected
        return "OVERRIDE", "Header empty or not detectable."

    # ── footer ────────────────────────────────────────────────────────────
    if check_type == "footer":
        footer = letter_metadata.get("footer", {})
        if footer.get("text") or footer.get("has_page_number"):
            return "CONFIRMED", template_expected
        return "OVERRIDE", "Footer empty or not detectable."

    # ── format ────────────────────────────────────────────────────────────
    if check_type == "format":
        if letter_metadata.get("paragraphs"):
            return "CONFIRMED", template_expected
        return "INCONCLUSIVE", template_expected

    # ── content ───────────────────────────────────────────────────────────
    if check_type == "content":
            paragraphs = letter_metadata.get("paragraphs", [])
            if not paragraphs:
                return "OVERRIDE", "No content/paragraphs found in document."

            # ── Check if step is about conditional logic ─────────────────────
            step_desc = step.get("step_description", "").lower()
            step_target = step.get("target", "").lower()

            conditional_keywords = [
                "conditional text", "conditional content", "conditional section",
                "conditional rendering", "conditional display",
                "conditionally", "condition is met", "condition is not met",
                "displayed when condition", "visible only when condition",
                "not displayed when condition", "if/else", "if else",
                "conditional logic", "conditional statement"
            ]

            is_conditional_step = any(kw in step_desc or kw in step_target for kw in conditional_keywords)

            if is_conditional_step:
                # Build full letter text to search for actual conditional markers
                all_letter_text = " ".join(p.get("text", "").lower() for p in paragraphs)
                for heading in letter_metadata.get("headings", []):
                    all_letter_text += " " + heading.get("text", "").lower()
                for table in letter_metadata.get("tables", []):
                    for row in table.get("rows", []):
                        all_letter_text += " " + " ".join(cell.lower() for cell in row if cell)

                conditional_markers = [
                    # Template syntax
                    "{{#if", "{{#unless", "{{#each", "{{else}}",
                    "<<if", "<<else",
                    "{%", "{% if", "{% else",
                    "#if(", "#else",
                    "[if ", "[else]",
                    # Natural language conditional indicators
                    "if applicable", "if yes", "if no",
                    "if the member", "if the patient",
                    "if enrolled", "if not enrolled",
                    "when applicable", "where applicable",
                ]

                has_conditions = any(marker in all_letter_text for marker in conditional_markers)

                if not has_conditions:
                    logger.info(f"  [CONTENT-CHECK] Conditional step but no conditional logic found in letter")
                    return "OVERRIDE", "No conditional logic (if/else) found in letter content. Step not applicable."
                return "CONFIRMED", template_expected


            # ── Check if step references specific content that must exist ─────
            step_desc = step.get("step_description", "")
            step_target = step.get("target", "")

            # Build searchable text from all letter paragraphs
            all_letter_text = " ".join(
                p.get("text", "").lower() for p in paragraphs
            )
            # Also include heading text
            for heading in letter_metadata.get("headings", []):
                all_letter_text += " " + heading.get("text", "").lower()
            # Also include table cell text for thorough search
            for table in letter_metadata.get("tables", []):
                for row in table.get("rows", []):
                    all_letter_text += " " + " ".join(cell.lower() for cell in row if cell)

            # Extract specific content keywords from step description/target
            specific_content_keywords = _extract_specific_content_keywords(step_desc, step_target)

            if specific_content_keywords:
                # Check if ANY of the specific keywords appear in letter text
                found = any(kw in all_letter_text for kw in specific_content_keywords)
                if not found:
                    missing = ", ".join(specific_content_keywords)
                    logger.info(f"  [CONTENT-CHECK] Specific content '{missing}' not found in letter text")
                    return "OVERRIDE", f"Specific content '{missing}' not found in letter text. Step not applicable."
                return "CONFIRMED", template_expected

            # No specific keywords detected — generic content step, confirm if paragraphs exist
            return "CONFIRMED", template_expected

    # ── structure ─────────────────────────────────────────────────────────
    if check_type == "structure":
        has_headings = len(letter_metadata.get("headings", [])) > 0
        has_tables   = len(letter_metadata.get("tables", [])) > 0
        step_desc    = step.get("step_description", "").lower()

        if "table" in step_desc:
            if not has_tables:
                return "OVERRIDE", "No tables found in document. Step not applicable."
            return "CONFIRMED", template_expected

        if "heading" in step_desc:
            if not has_headings:
                return "OVERRIDE", "No headings found in document. Step not applicable."
            return "CONFIRMED", template_expected

        if has_headings or has_tables:
            return "CONFIRMED", template_expected
        return "INCONCLUSIVE", template_expected

    # ── fallback - all other check_types go to LLM agent ─────────────────
    return "INCONCLUSIVE", template_expected
    
# ── Step filtering by test case name scope ─────────────────────────────────────

SCOPE_FILTER_MAP = {
    "qr code": {
        "check_types": ["image"],
        "step_keywords": ["qr", "qr code", "barcode", "scan"]
    },
    "logo": {
        "check_types": ["image"],
        "step_keywords": ["logo", "kp logo", "company logo", "brand"]
    },
    "image": {
        "check_types": ["image"],
        "step_keywords": ["image", "logo", "qr", "photo", "picture", "graphic"]
    },
    "margin": {
        "check_types": ["margin"],
        "step_keywords": ["margin", "page size", "indentation", "indent"]
    },
    "layout": {
        "check_types": ["margin", "format", "structure"],
        "step_keywords": ["margin", "layout", "format", "alignment", "spacing", "indent", "heading", "structure", "page size"]
    },
    "header": {
        "check_types": ["header"],
        "step_keywords": ["header"]
    },
    "footer": {
        "check_types": ["footer"],
        "step_keywords": ["footer", "page number"]
    },
    "format": {
        "check_types": ["format"],
        "step_keywords": ["bold", "italic", "underline", "font", "alignment", "format", "spacing"]
    },
    "content": {
        "check_types": ["content"],
        "step_keywords": ["content", "text", "spelling", "variable", "url", "phone", "address", "name", "date"]
    },
    "structure": {
        "check_types": ["structure"],
        "step_keywords": ["heading", "table", "paragraph", "page break", "structure"]
    },
}

ALL_STEPS_KEYWORDS = [
    "all test case", "all steps", "all validation", "full validation",
    "full test", "complete validation", "complete test", "end to end",
    "end-to-end", "e2e", "comprehensive", "overall"
]


step_filter_prompt = PromptTemplate(
    input_variables=["test_case_name", "steps_json"],
    template="""
    You are a test step filter. Given a test case name and a list of extracted test steps,
    determine which steps are relevant to the test case name.

    ---
    ### Test Case Name:
    {test_case_name}

    ---
    ### Available Steps:
    {steps_json}

    ---
    ### Your Task:
    Return ONLY the step_number values of steps that are relevant to the test case name.
    
    Rules:
    - Interpret the test case name's intent — what is the user trying to validate?
    - Include steps that directly or indirectly relate to that intent
    - If the test case name is vague but leans toward a category, include steps from that category
    - Be inclusive rather than exclusive — if a step could reasonably be related, include it
    - Do NOT include steps that are clearly unrelated to the test case name's intent

    Return a JSON object ONLY:
    {{
        "relevant_step_numbers": [1, 3, 5],
        "reasoning": "<one sentence explaining your filtering logic>"
    }}

    Return only valid JSON, no markdown, no explanation.
    """
)


async def filter_steps_by_test_case_scope(
    test_case_name: str,
    structured_steps: list[dict]
) -> list[dict]:
    """
    In E2E mode we do not filter steps by the test case name.
    Always return all extracted steps (re-numbered) so the pipeline runs end-to-end.
    """
    if not structured_steps:
        return []

    # Re-number to ensure sequential step_numbers
    for i, step in enumerate(structured_steps):
        step["step_number"] = i + 1

    logger.info(f"[SCOPE] '{test_case_name}' → E2E mode: returning all {len(structured_steps)} steps")
    return structured_steps


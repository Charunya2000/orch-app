from langchain_core.prompts import PromptTemplate


gen_prompt_template = PromptTemplate(
    input_variables=["context", "test_case_name", "expected_steps", "has_template_match", "step_count_instruction"],
    template="""
    ...existing code...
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
    - If the metadata clearly shows the element EXISTS -> INCLUDE
    - If the metadata clearly shows the element does NOT exist -> EXCLUDE
    - When in doubt -> INCLUDE (better to over-test than under-test)

    Return a JSON array ONLY - one entry per step in the same order:
    [
        {{"step_number": 1, "decision": "INCLUDE", "reason": "..."}},
        {{"step_number": 2, "decision": "EXCLUDE", "reason": "..."}}
    ]
    Return only valid JSON, no markdown.
    """
)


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
    - If the metadata clearly shows the element exists -> INCLUDE
    - If the metadata clearly shows the element does NOT exist -> EXCLUDE
    - If you cannot reasonably determine from metadata alone -> INCLUDE
      (when in doubt, include the step - it's better to over-test than under-test)

    Return a JSON object ONLY:
    {{
        "decision": "INCLUDE" or "EXCLUDE",
        "reason": "<one sentence explanation>"
    }}

    Return only valid JSON, no markdown, no explanation.
    """
)


# New simplified prompt v2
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
      (use as many sub-steps as needed to fully cover the step - minimum 2, no hard maximum)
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
    - Interpret the test case name's intent - what is the user trying to validate?
    - Include steps that directly or indirectly relate to that intent
    - If the test case name is vague but leans toward a category, include steps from that category
    - Be inclusive rather than exclusive - if a step could reasonably be related, include it
    - Do NOT include steps that are clearly unrelated to the test case name's intent

    Return a JSON object ONLY:
    {{
        "relevant_step_numbers": [1, 3, 5],
        "reasoning": "<one sentence explaining your filtering logic>"
    }}

    Return only valid JSON, no markdown, no explanation.
    """
)

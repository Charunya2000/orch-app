from langchain_openai import AzureChatOpenAI
from langchain.prompts import ChatPromptTemplate
from langchain.output_parsers import PydanticOutputParser
from pydantic import BaseModel, Field
from typing import List, Dict, Any
import json
import os


#from app.config import Config
#global_config = Config()
with open("_config/config.properties", 'r') as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith('#'):
            key, value = line.split('=', 1)
            os.environ[key.strip()] = value.strip()



AZURE_COSMOS_STRING = os.environ.get("AZURE_COSMOS_STRING","")
AZURE_BLOB_STRING = os.environ.get("AZURE_BLOB_STRING", "")
SEARCH_ENDPOINT = os.environ.get("SEARCH_ENDPOINT", "")
SEARCH_KEY = os.environ.get("SEARCH_KEY", "")
AZURE_OPENAI_ENDPOINT = os.environ.get("AZURE_OPENAI_ENDPOINT_UAT", "")
AZURE_OPENAI_API_KEY = os.environ.get("AZURE_OPENAI_API_KEY_UAT", "")
DEPLOYMENT_NAME_GEN = os.environ.get("DEPLOYMENT_NAME_GEN", "gpt-4o-aisvc")
DEPLOYMENT_NAME_EMBED = os.environ.get("DEPLOYMENT_NAME_EMBED", "text-embedding-ada-002-aisvc")
AZURE_OPENAI_API_VERSION = os.environ.get("AZURE_OPENAI_API_VERSION", "2024-08-01-preview")

# Initialize the Azure OpenAI LLM
llm = AzureChatOpenAI(
    azure_endpoint=AZURE_OPENAI_ENDPOINT,
    api_key=AZURE_OPENAI_API_KEY,
    api_version=AZURE_OPENAI_API_VERSION,
    deployment_name=DEPLOYMENT_NAME_GEN,
    openai_api_type="azure",
    temperature=0.0  
)

# System prompt for initial text processing and structure identification
initial_system_prompt = """
You are an expert system specialized in extracting Rough Order of Magnitude (ROM) estimation data from unstructured text inputs. 
Your task is to analyze the provided text and identify the following sections:
1. Overview
2. Scope (In-Scope and Out-of-Scope)
3. Assumptions
4. Issues & Risks
5. ROM Summary
6. Pre-Discovery ROM Details

For each section, identify the key information and structured data. Be precise in your extraction.
Return a JSON object showing the identified sections and their content.
"""

initial_processing_template = ChatPromptTemplate.from_messages([
    ("system", initial_system_prompt),
    ("human", """
    Please analyze the following ROM document and identify all the relevant sections.
    Provide your analysis as structured data that can be further processed.
    
    Document:
    {rom_document}
    """)
])

def extract_rom_structure(rom_document: str):
    chain = initial_processing_template | llm
    result = chain.invoke({"rom_document": rom_document})
    return result.content


# Define Pydantic models for structured output parsing
class Vendor(BaseModel):
    type: str = Field(description="Type of vendor (current or proposed)")
    name: str = Field(description="Name of the vendor")

class ROMSummaryRow(BaseModel):
    description: str = Field(description="Description of the ROM item")
    rom: str = Field(description="Cost estimate for the ROM item")
    executive_summary: str = Field(description="Executive summary explaining the ROM estimate")

class ROMDetailRow(BaseModel):
    serial: int = Field(description="Serial number of the ROM detail item")
    team: str = Field(description="Application or team name")
    rom: str = Field(description="High-level ROM estimate in k$")
    estimating_assumptions: str = Field(description="Assumptions used for estimating")

class ConsolidatedEntities(BaseModel):
    vendors: List[Vendor] = Field(description="List of vendors mentioned in the ROM")
    markets: List[str] = Field(description="List of markets mentioned in the ROM")
    it_teams: List[str] = Field(description="List of IT teams involved in the ROM")
    deployment_model: str = Field(description="Deployment model if mentioned")
    confidence_level: str = Field(description="Confidence level of the ROM estimate")

class ROMData(BaseModel):
    project: Dict[str, str] = Field(description="Project details including ID, title, and description")
    overview: Dict[str, str] = Field(description="Overview information including initiative, intake, and narrative")
    scope: Dict[str, List[str]] = Field(description="Scope details including in-scope and out-of-scope items")
    assumptions: List[str] = Field(description="List of assumptions")
    issues_and_risks: List[str] = Field(description="List of issues and risks")
    rom_summary: Dict[str, Any] = Field(description="ROM summary with header and rows")
    pre_discovery_rom_details: Dict[str, Any] = Field(description="Pre-discovery ROM details with header and rows")
    consolidated_entities: ConsolidatedEntities = Field(description="Consolidated entities extracted from the ROM")

# Create a parser for the Pydantic model
parser = PydanticOutputParser(pydantic_object=ROMData)

# Detailed extraction prompt
detailed_extraction_prompt = """
You are an expert system for extracting and structuring Rough Order of Magnitude (ROM) estimation data.

Your task is to convert the identified ROM sections into a well-structured JSON format following this schema:

{format_instructions}

Important guidelines:
1. Create a clear, descriptive project title that's more professional than the raw ID
2. Format all monetary values consistently
3. Clean up and standardize all text (fix typos, use proper capitalization)
4. In the consolidated_entities section, extract and categorize all vendors, markets, and IT teams mentioned
5. Provide confidence level as specified in the document
6. For deployment_model, extract this if mentioned or use "Containerized App via ACR & App Service" as default
7. Make sure all numerical values in tables are properly extracted and formatted

The ROM sections have been identified as follows:
{identified_sections}

Return ONLY the structured JSON data following the schema above.
"""

# Create prompt template with format_instructions and identified_sections as inputs
detailed_template = ChatPromptTemplate.from_template(detailed_extraction_prompt)
detailed_template = detailed_template.partial(
    format_instructions=parser.get_format_instructions()
)

def extract_detailed_rom(identified_sections: str):
    chain = detailed_template | llm | parser
    result = chain.invoke({"identified_sections": identified_sections})
    return result

# Specialized prompt for handling tables in ROM documents
table_extraction_prompt = """
You are an expert in extracting tabular data from text. 

Your task is to parse tables from the ROM document, specifically:
1. ROM Summary table
2. Pre-Discovery ROM Details table

For each table:
- Identify column headers
- Extract all rows with their values
- Preserve the structure of the data
- Format numbers and currency values consistently

The ROM document contains tables formatted with "|" separators or other formatting.
Parse these tables into structured data suitable for JSON conversion.

Tables to extract:
{table_sections}

Return the parsed tables in a JSON format with 'rom_summary' and 'pre_discovery_rom_details' as top-level keys.
Each table should have 'header' (array of column names) and 'rows' (array of objects with key-value pairs).
"""

table_template = ChatPromptTemplate.from_template(table_extraction_prompt)

def extract_rom_tables(table_sections: str):
    chain = table_template | llm
    result = chain.invoke({"table_sections": table_sections})
    return result.content

# Specialized prompt for extracting key entities
entity_extraction_prompt = """
You are an expert in entity recognition and extraction from technical documents.

Your task is to extract key entities from the ROM document including:
1. Vendors (both current and proposed)
2. Markets mentioned
3. IT teams and applications
4. Deployment models
5. Confidence levels

For each entity type, provide a structured list with as much context as possible.
For vendors, distinguish between current vendors and proposed/new vendors.

ROM document for entity extraction:
{rom_document}

Return the extracted entities in a JSON format suitable for the 'consolidated_entities' section of our ROM schema.
"""

entity_template = ChatPromptTemplate.from_template(entity_extraction_prompt)

def extract_rom_entities(rom_document: str):
    chain = entity_template | llm
    result = chain.invoke({"rom_document": rom_document})
    return result.content


def process_rom_document(rom_document: str):
    """
    Process a ROM document through multiple specialized extraction steps
    to produce a complete, structured JSON output.
    """
    # Initial structure identification
    identified_sections = extract_rom_structure(rom_document)
    
    # Extract tables specifically (they often need special handling)
    table_sections = ""
    if "ROM Summary" in rom_document:
        table_sections += "ROM Summary:\n" + rom_document.split("ROM Summary")[1].split("Pre-Discovery ROM")[0]
    if "Pre-Discovery ROM" in rom_document:
        table_sections += "\nPre-Discovery ROM:\n" + rom_document.split("Pre-Discovery ROM")[1]
    
    parsed_tables = extract_rom_tables(table_sections)
    
    # Extract entities specifically
    extracted_entities = extract_rom_entities(rom_document)
    
    # Detailed extraction of the full ROM data
    # Combine all the information for the final detailed extraction
    combined_input = f"""
    {identified_sections}
    
    PARSED TABLES:
    {parsed_tables}
    
    EXTRACTED ENTITIES:
    {extracted_entities}
    """
    
    # Get the final structured ROM data
    rom_data = extract_detailed_rom(combined_input)
    
    return rom_data


# Final refinement prompt to ensure the output is high-quality
refinement_prompt = """
You are a quality assurance expert for structured data extraction.

Review the following JSON output from our ROM extraction process and ensure:
1. All required fields are present and properly populated
2. Monetary values are consistently formatted
3. Text is clean, professional, and free of errors
4. Entities are correctly identified and categorized
5. The structure follows our schema exactly

If you find any issues, correct them directly in the JSON.

JSON to review:
{json_output}

Return the refined JSON. NO additional commentary!
"""

refinement_template = ChatPromptTemplate.from_template(refinement_prompt)

def refine_rom_json(json_output: str):
    chain = refinement_template | llm
    result = chain.invoke({"json_output": json_output})
    json_result = result.content
    
    # Convert to dictionary for further processing
    try:
        # Clean the result if it has markdown code blocks
        if json_result.startswith("```json"):
            json_result = json_result.replace("```json", "", 1)
            if json_result.endswith("```"):
                json_result = json_result[:-3]
        
        rom_data = json.loads(json_result.strip())
        return rom_data
    except json.JSONDecodeError as e:
        print(f"Error parsing refined JSON: {e}")
        return None

if __name__ == "__main__":
    with open("data/_rom/Products_Pre-Discovery_ROM_CR2326_New_CDHC_Vendor_Impl.txt", "r") as f:
        rom_document = f.read()
    
    processed_rom = process_rom_document(rom_document)

    rom_json = refine_rom_json(processed_rom)
    with open(f"data/_rom/CR2326.json", "w") as f:
        json.dump(rom_json, f, indent=2)

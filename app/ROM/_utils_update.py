import base64
import io
import json
import re
from typing import List, Optional, Dict, Any, Tuple
from fastapi import UploadFile
from pptx import Presentation
import openpyxl
from langchain_core.messages import SystemMessage, HumanMessage
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings
from azure.storage.blob import BlobServiceClient
from azure.search.documents import SearchClient
from azure.core.credentials import AzureKeyCredential
import logging

from app.config import Config
# Initialize global config
global_config = Config()

# Import reference data manager for ROM estimation enhancements
from app.ROM._reference_data import reference_data_manager

# Import intelligent LLM wrapper with reasoning support
from app.ROM._llm import (
    get_rom_llm, invoke_rom_llm, detect_regions_from_text,
    estimate_task_complexity, ROMIntelligentLLM
)

import os

# Configure logging
logger = logging.getLogger(__name__)


# Validate required configuration
def validate_config():
    """Validate that all required configuration values are present"""
    required_configs = [
        'AZURE_OPENAI_ENDPOINT',
        'AZURE_OPENAI_API_KEY', 
        'AZURE_OPENAI_API_VERSION',
        'DEPLOYMENT_NAME_GEN',
        'DEPLOYMENT_NAME_EMBED',
        'AZURE_BLOB_STRING',
        'SEARCH_ENDPOINT',
        'SEARCH_KEY',
        'CONTAINER_NAME'
    ]
    
    missing_configs = []
    for config in required_configs:
        if not hasattr(global_config, config) or not getattr(global_config, config):
            missing_configs.append(config)
    
    if missing_configs:
        raise ValueError(f"Missing required configuration: {', '.join(missing_configs)}")


# Validate configuration on import
try:
    validate_config()
    logger.info("Configuration validation passed")
except Exception as e:
    logger.warning(f"Configuration validation failed: {e}. Some features may not work properly.")

# Make index name configurable
SEARCH_INDEX_NAME = getattr(global_config, 'SEARCH_INDEX_NAME', 'rom-001')


# Initialize LLM with error handling
try:
    #llm  = create_llm()
    
    llm = AzureChatOpenAI(
        azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
        api_key=global_config.AZURE_OPENAI_API_KEY,
        api_version=global_config.AZURE_OPENAI_API_VERSION,
        deployment_name=global_config.DEPLOYMENT_NAME_GEN,
        openai_api_type="azure",
        temperature=getattr(global_config, 'LLM_TEMPERATURE', 0),
        max_tokens=getattr(global_config, 'LLM_MAX_TOKENS', 4000),
        timeout=getattr(global_config, 'LLM_TIMEOUT', None),
        max_retries=getattr(global_config, 'LLM_MAX_RETRIES', 2)
    )

    logger.info("LLM initialized successfully")
except Exception as e:
    logger.error(f"Failed to initialize LLM: {e}")
    llm = None

# Initialize embeddings model with error handling
try:
    embeddings = AzureOpenAIEmbeddings(
        model=global_config.DEPLOYMENT_NAME_EMBED,
        azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
        api_key=global_config.AZURE_OPENAI_API_KEY,
        openai_api_version=global_config.AZURE_OPENAI_API_VERSION, 
    )
    logger.info("Embeddings model initialized successfully")
except Exception as e:
    logger.error(f"Failed to initialize embeddings: {e}")
    embeddings = None



# Initialize blob client with error handling
try:
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    logger.info("Blob service client initialized successfully")
except Exception as e:
    logger.error(f"Failed to initialize blob client: {e}")
    blob_service_client = None

# Initialize search client with error handling
try:
    search_client = SearchClient(
        endpoint=global_config.SEARCH_ENDPOINT,
        index_name=SEARCH_INDEX_NAME,
        credential=AzureKeyCredential(global_config.SEARCH_KEY)
    )
    logger.info("Search client initialized successfully")
except Exception as e:
    logger.error(f"Failed to initialize search client: {e}")
    search_client = None


def clean_json_response(response_content: str) -> str:
    """Clean JSON response by removing markdown code blocks and extra formatting"""
    content = response_content.strip()
    
    # Remove markdown code blocks
    if content.startswith('```json'):
        content = content[7:]  # Remove ```json
    elif content.startswith('```'):
        content = content[3:]   # Remove ```
    
    if content.endswith('```'):
        content = content[:-3]  # Remove closing ```
    
    # Remove any leading/trailing whitespace
    content = content.strip()
    
    # Try to extract just the JSON object part using quote-aware brace matching
    start_idx = content.find('{')
    if start_idx != -1:
        brace_count = 0
        end_idx = start_idx
        in_string = False
        escaped = False
        for i in range(start_idx, len(content)):
            ch = content[i]
            if escaped:
                escaped = False
                continue
            if ch == '\\':
                escaped = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if not in_string:
                if ch == '{':
                    brace_count += 1
                elif ch == '}':
                    brace_count -= 1
                    if brace_count == 0:
                        end_idx = i
                        break
        
        if end_idx > start_idx:
            content = content[start_idx:end_idx + 1]
    
    return content


def _repair_json_with_llm(raw_content: str, schema_hint: str = "") -> Optional[Dict[str, Any]]:
    """Ask LLM to convert malformed JSON-like output into valid strict JSON."""
    if not raw_content:
        return None

    fix_system_prompt = (
        "You are a strict JSON repair utility. "
        "Convert malformed JSON-like content into valid JSON. "
        "Do not add commentary, markdown, or code fences. "
        "Return ONLY one valid JSON object."
    )
    fix_user_prompt = (
        "Repair this malformed JSON into valid JSON. "
        "Preserve intent and keys as much as possible.\n\n"
        f"Schema hint (if present):\n{schema_hint}\n\n"
        f"Malformed content:\n{raw_content}"
    )

    try:
        repaired = invoke_rom_llm(
            system_prompt=fix_system_prompt,
            user_prompt=fix_user_prompt,
            task_type="json_repair",
            input_text=raw_content[:8000],
            reasoning_effort="low",
            max_tokens=2500,
            expect_json=True,
            temperature=0,
        )
        if repaired.get("success") and repaired.get("json"):
            return repaired["json"]

        # Secondary parse from raw content if json field is not populated
        repaired_content = repaired.get("content") if isinstance(repaired, dict) else ""
        if repaired_content:
            return json.loads(clean_json_response(repaired_content))
    except Exception as e:
        logger.warning(f"[JSON_REPAIR] Failed to repair malformed JSON: {e}")

    return None



def open_image_as_base64(file_content: bytes, filename: str) -> str:
    """Exact same function as image_prep.py but for file content"""
    try:
        image_base64 = base64.b64encode(file_content).decode("utf-8")
        imagetype = filename.split('.')[-1]
        return f"data:image/{imagetype};base64,{image_base64}"
    except Exception as e:
        return f"Error converting image: {str(e)}"


def _token_set(text: str) -> set:
    if not text:
        return set()
    return set(t.lower() for t in re.findall(r"\w+", text))


def _compute_lexical_score(hit: Dict[str, Any], query: str, field_boosts: Optional[Dict[str, float]] = None) -> float:
    """Compute a simple lexical overlap score between query tokens and selected fields on the hit.

    field_boosts: mapping of field name -> boost multiplier (default weights applied if None)
    Returns a score in [0, 1].
    """
    if field_boosts is None:
        field_boosts = {
            'title': 3.0,
            'overview_narrative': 2.0,
            'description': 1.5,
            'full_text_content': 1.0,
        }

    query_tokens = _token_set(query)
    if not query_tokens:
        return 0.0

    total_weight = 0.0
    matched_weight = 0.0

    for field, boost in field_boosts.items():
        total_weight += boost
        field_val = hit.get(field)
        if isinstance(field_val, list):
            field_text = ' '.join([str(x) for x in field_val if x])
        else:
            field_text = str(field_val or '')

        field_tokens = _token_set(field_text)
        if not field_tokens:
            continue

        common = query_tokens & field_tokens
        # per-field ratio
        ratio = len(common) / max(len(query_tokens), 1)
        matched_weight += boost * ratio

    if total_weight <= 0:
        return 0.0

    return matched_weight / total_weight



def _normalize_scores(values: List[float]) -> List[float]:
    if not values:
        return []
    mn = min(values)
    mx = max(values)
    if mx <= mn:
        return [1.0 for _ in values]
    return [(v - mn) / (mx - mn) for v in values]

def _rerank_candidates(candidates: List[Dict[str, Any]], query: str, top_k: int = 1,
                       vector_weight: float = 0.7, lexical_weight: float = 0.3) -> List[Dict[str, Any]]:
    """Rerank hits by blending normalized vector score with lexical overlap.

    Expects each candidate to have '@search.score' or 'score' containing the vector/combined score from the service.
    Adds fields: 'vector_score', 'lexical_score', 'final_score'.
    """
    # Extract raw vector scores
    raw_vec = []
    for c in candidates:
        raw_vec.append(float(c.get('@search.score', c.get('score', 0.0) or 0.0)))

    vec_norm = _normalize_scores(raw_vec)

    # Compute lexical scores per candidate
    lexical_scores = [ _compute_lexical_score(c, query) for c in candidates ]

    # Normalize lexical scores (they are already in 0-1 range loosely, but normalize anyway)
    lex_norm = _normalize_scores(lexical_scores)

    reranked = []
    for i, c in enumerate(candidates):
        v = vec_norm[i]
        l = lex_norm[i]
        final = vector_weight * v + lexical_weight * l
        # attach breakdown for diagnostics
        c_copy = {k: v for k, v in c.items() if k != '@search.score'}
        c_copy['vector_score'] = v
        c_copy['lexical_score'] = l
        c_copy['final_score'] = final
        reranked.append(c_copy)

    reranked.sort(key=lambda x: x['final_score'], reverse=True)
    return reranked[:top_k]


def process_image(prompt_chat, base64_image):
    """Process image using LLM vision capabilities"""
    if not llm:
        logger.error("LLM not initialized, cannot process image")
        return "Error: LLM not available for image processing"
        
    try:
        messages = [
            SystemMessage(content="You are an AI that describes image, extract content & context of the image accurately."),
            HumanMessage(content=[
                {"type": "text", "text": f"{prompt_chat} : \n\n Describe the image"},
                {"type": "image_url", "image_url": {"url": base64_image}}
            ])
        ]
        
        response = llm.invoke(messages)
        return response.content
    
    except Exception as e:
        logger.error(f"Error processing image: {e}")
        return f"Error processing image: {str(e)}"


def extract_text_from_pptx(file_content: bytes, filename: str) -> str:
    """Extract text from PPTX file"""
    try:
        pptx_file = io.BytesIO(file_content)
        presentation = Presentation(pptx_file)
        
        extracted_content = []
        slide_number = 1
        
        for slide in presentation.slides:
            slide_content = []
            slide_content.append(f"\n=== SLIDE {slide_number} ===")
            
            for shape in slide.shapes:
                if hasattr(shape, "text") and shape.text.strip():
                    slide_content.append(shape.text.strip())
                
                if shape.has_table:
                    table = shape.table
                    for row in table.rows:
                        row_data = []
                        for cell in row.cells:
                            if cell.text.strip():
                                row_data.append(cell.text.strip())
                        if row_data:
                            slide_content.append(" | ".join(row_data))
            
            if slide.has_notes_slide:
                notes_slide = slide.notes_slide
                if notes_slide.notes_text_frame.text.strip():
                    slide_content.append(f"NOTES: {notes_slide.notes_text_frame.text.strip()}")
            
            if len(slide_content) > 1:
                extracted_content.extend(slide_content)
            
            slide_number += 1
        
        return "\n".join(extracted_content) if extracted_content else "No content found"
        
    except Exception as e:
        return f"Error extracting PPTX: {str(e)}"


def extract_text_from_xlsx(file_content: bytes, filename: str, max_rows: int = 200) -> str:
    """
    Extract text from the first sheet of an XLSX file.

    Rules:
    - Only the FIRST worksheet is read (avoids context explosion on multi-sheet workbooks).
    - At most `max_rows` data rows are read (default 200).
    - Images in the workbook are silently ignored.
    - Empty cells and rows that are entirely blank are skipped to minimise token usage.
    - Cell values are stripped and joined with " | "; rows are newline-separated.
    """
    try:
        wb = openpyxl.load_workbook(
            io.BytesIO(file_content),
            read_only=True,   # faster, no image decoding
            data_only=True,   # return computed cell values, not formulas
        )
        sheet = wb.worksheets[0]   # first sheet only
        sheet_name = wb.sheetnames[0]

        lines = [f"=== SHEET: {sheet_name} (first sheet, up to {max_rows} rows) ==="]
        rows_read = 0

        for row in sheet.iter_rows(values_only=True):
            if rows_read >= max_rows:
                lines.append(f"[TRUNCATED — only first {max_rows} rows shown]")
                break

            # Convert every cell to string, strip whitespace, skip None/empty
            cells = [str(cell).strip() for cell in row if cell is not None and str(cell).strip()]
            if not cells:          # skip entirely blank rows
                continue

            lines.append(" | ".join(cells))
            rows_read += 1

        wb.close()
        return "\n".join(lines) if len(lines) > 1 else "No content found in first sheet"

    except Exception as e:
        return f"Error extracting XLSX: {str(e)}"


async def process_file_uploads_aggregated(files: List[UploadFile], context: str = "Extract content") -> str:
    """Process files and return combined content"""
    if not files:
        return ""
    
    all_content = []
    
    for file in files:
        try:
            if not file or not file.filename:
                continue
                
            file_content = await file.read()
            file_extension = file.filename.split('.')[-1].lower()
            
            if file_extension == 'pptx':
                content = extract_text_from_pptx(file_content, file.filename)
                if content and not content.startswith("Error"):
                    all_content.append(f"FROM {file.filename}:\n{content}")

            elif file_extension == 'xlsx':
                content = extract_text_from_xlsx(file_content, file.filename)
                if content and not content.startswith("Error"):
                    all_content.append(f"FROM {file.filename}:\n{content}")
                    
            elif file_extension == 'png':
                base64_image = open_image_as_base64(file_content, file.filename)
                if not base64_image.startswith("Error"):
                    image_content = process_image(context, base64_image)
                    if not image_content.startswith("Error"):
                        all_content.append(f"FROM {file.filename}:\n{image_content}")
                
        except Exception as e:
            logger.error(f"Error processing {file.filename}: {e}")
            continue
    
    return "\n\n".join(all_content)


async def save_to_blob(content: str, blob_path: str) -> bool:
    """Save content to Azure Blob Storage"""
    if not blob_service_client:
        logger.error("Blob service client not initialized")
        return False
        
    try:
        blob_client = blob_service_client.get_blob_client(
            container=global_config.CONTAINER_NAME, 
            blob=blob_path
        )
        blob_client.upload_blob(content, overwrite=True)
        return True
    except Exception as e:
        logger.error(f"Error saving to blob {blob_path}: {e}")
        return False


def _build_project_ids_filter(project_ids: List[str]) -> Optional[str]:
    """Build OData filter for a list of project IDs."""
    clean_ids = [str(project_id).replace("'", "''").strip() for project_id in (project_ids or []) if str(project_id).strip()]
    if not clean_ids:
        return None
    clauses = [f"project_id eq '{project_id}'" for project_id in clean_ids]
    return " or ".join(clauses)


def _build_project_titles_filter(project_titles: List[str]) -> Optional[str]:
    """Build OData filter for a list of project titles."""
    clean_titles = [str(project_title).replace("'", "''").strip() for project_title in (project_titles or []) if str(project_title).strip()]
    if not clean_titles:
        return None
    clauses = [f"project_title eq '{project_title}'" for project_title in clean_titles]
    return " or ".join(clauses)


async def search_roms_by_project_ids(project_ids: List[str], project_titles: Optional[List[str]] = None, top_k: int = 3) -> List[str]:
    """Fetch ROM full_text_content by explicit project IDs.

    Used as a reliable alternative when user-selected IDs are provided.
    """
    if not search_client:
        logger.error("Search client not configured for project-id ROM fetch")
        raise RuntimeError("Search client not configured")

    selected_ids = [str(project_id).strip() for project_id in (project_ids or []) if str(project_id).strip()]
    if not selected_ids:
        return []

    selected_titles = [str(project_title).strip() for project_title in (project_titles or []) if str(project_title).strip()]

    try:
        content_by_project_id: Dict[str, str] = {}
        selected_set = set(selected_ids)

        # Attempt 0: title-based filter (project_title is filterable in index)
        if selected_titles:
            title_filter_expr = _build_project_titles_filter(selected_titles)
            if title_filter_expr:
                title_results = search_client.search(
                    search_text="*",
                    filter=title_filter_expr,
                    top=max(len(selected_ids) * 5, len(selected_titles) * 5, top_k),
                    select=["project_id", "project_title", "full_text_content"],
                )
                for result in title_results:
                    result_project_id = str(result.get("project_id", "")).strip()
                    full_text_content = result.get("full_text_content", "")
                    if result_project_id in selected_set and full_text_content and result_project_id not in content_by_project_id:
                        content_by_project_id[result_project_id] = full_text_content
                logger.info(
                    "Title-filter retrieval resolved %s/%s selected ROM IDs",
                    len(content_by_project_id),
                    len(selected_ids),
                )

        # Attempt 1: direct key lookups (works when selected ID is the index key)
        unresolved_ids: List[str] = [project_id for project_id in selected_ids if project_id not in content_by_project_id]
        for project_id in list(unresolved_ids):
            try:
                doc = search_client.get_document(
                    key=project_id,
                    selected_fields=["project_id", "project_title", "full_text_content"],
                )
                full_text_content = doc.get("full_text_content", "") if isinstance(doc, dict) else ""
                if full_text_content:
                    content_by_project_id[project_id] = full_text_content
                    unresolved_ids.remove(project_id)
            except Exception:
                continue

        # Attempt 2: fallback scan (no $filter dependency; handles non-filterable project_id)
        if unresolved_ids:
            unresolved_set = set(unresolved_ids)
            scan_limit = max(1000, len(unresolved_ids) * 500)
            page_size = 200
            scanned = 0
            skip = 0

            while unresolved_set and scanned < scan_limit:
                batch = list(
                    search_client.search(
                        search_text="*",
                        top=page_size,
                        skip=skip,
                        select=["project_id", "project_title", "full_text_content"],
                    )
                )

                if not batch:
                    break

                scanned += len(batch)
                skip += len(batch)

                for result in batch:
                    result_project_id = str(result.get("project_id", "")).strip()
                    full_text_content = result.get("full_text_content", "")
                    if (
                        result_project_id in unresolved_set
                        and full_text_content
                        and result_project_id not in content_by_project_id
                    ):
                        content_by_project_id[result_project_id] = full_text_content
                        unresolved_set.remove(result_project_id)

            unresolved_ids = [project_id for project_id in unresolved_ids if project_id not in content_by_project_id]

        # Preserve user-selected order
        ordered_contents = [
            content_by_project_id[project_id]
            for project_id in selected_ids
            if project_id in content_by_project_id
        ]

        logger.info(
            "Fetched %s ROM content strings via explicit project IDs (requested=%s, missing=%s)",
            len(ordered_contents),
            len(selected_ids),
            len(unresolved_ids),
        )
        if unresolved_ids:
            logger.warning("Could not resolve selected ROM project IDs: %s", unresolved_ids)

        return ordered_contents

    except Exception as e:
        logger.error(f"Project-id ROM fetch error: {e}")
        raise


async def search_similar_roms(query_text: str, top_k: int = 3) -> List[str]:
    """Search similar ROMs using pure semantic search.

    - Performs vector search only (no reranking)
    - Returns list of full_text_content strings from matching ROMs
    - Default top_k=3 for balanced coverage without token explosion
    """
    # Ensure search client and embeddings are configured
    if not search_client or not embeddings:
        logger.error("Search client or embeddings not configured for semantic search")
        raise RuntimeError("Search client or embeddings not configured")

    try:
        # Generate embedding for the query
        query_embedding = await embeddings.aembed_query(query_text)

        vector_query = {
            "kind": "vector",
            "vector": query_embedding,
            "fields": "content_vector",
            "k": top_k,
        }

        search_results = search_client.search(
            search_text="",
            vector_queries=[vector_query],
            top=top_k
        )

        # Extract full_text_content from results
        full_text_contents: List[str] = []
        for result in search_results:
            full_text_content = result.get("full_text_content", "")
            if full_text_content:
                full_text_contents.append(full_text_content)

        if not full_text_contents:
            logger.error("Semantic search completed but returned no results")
            raise RuntimeError("No similar ROMs found for the provided query")

        # # Rerank candidates using our local reranker (COMMENTED OUT)
        # reranked = _rerank_candidates(candidates, query_text, top_k=top_k)

        logger.info(f"Returning {len(full_text_contents)} similar ROM content strings")
        return full_text_contents

    except Exception as e:
        logger.error(f"Azure Search error: {e}")
        raise


async def hybrid_search_roms2(query_text: str, top_k: int = 3) -> List[Dict[str, Any]]:
    """Perform hybrid search (text + vector) without reranking.
    
    Returns raw search results from Azure Search with both text and vector matching.
    The return structure matches search_similar_roms for compatibility.
    
    Args:
        query_text: The search query
        top_k: Number of results to return (default: 3)
        
    Returns:
        List of search results as dictionaries
    """
    # Ensure search client and embeddings are configured
    if not search_client or not embeddings:
        logger.error("Search client or embeddings not configured for hybrid search")
        raise RuntimeError("Search client or embeddings not configured")

    try:
        print(f"[HYBRID_SEARCH] Query: '{query_text}'")
        
        # Generate embedding for the query
        query_embedding = await embeddings.aembed_query(query_text)

        # Configure vector query
        vector_query = {
            "kind": "vector",
            "vector": query_embedding,
            "fields": "content_vector",
            "k": top_k,
        }
        
        search_results = search_client.search(
            search_text=query_text,
            vector_queries=[vector_query],
            top=top_k,
            include_total_count=True,
            search_mode="all"
        )

        # Convert results to list of dictionaries
        results: List[Dict[str, Any]] = []
        
        for result in search_results:
            # Convert search result to dictionary, preserving all fields
            result_dict = dict(result)
            
            # Extract and normalize the score
            final_score = 0.0
            search_score_raw = result_dict.get('@search.score')
            score_raw = result_dict.get('score')
            
            if search_score_raw is not None:
                try:
                    final_score = float(search_score_raw)
                except (ValueError, TypeError) as e:
                    logger.error(f"Error converting @search.score: {e}")
                    final_score = 0.0
            elif score_raw is not None:
                try:
                    final_score = float(score_raw)
                except (ValueError, TypeError):
                    final_score = 0.0
            
            # Set the final score
            result_dict['score'] = final_score
            results.append(result_dict)

        if not results:
            logger.warning("Hybrid search completed but returned no results")
            return []

        # Sort by score descending
        results.sort(key=lambda x: x.get('score', 0.0), reverse=True)

        logger.info(f"Hybrid search returned {len(results)} results")
        return results

    except Exception as e:
        logger.error(f"Hybrid search error: {e}")
        print(f"[HYBRID_SEARCH] ❌ CRITICAL ERROR: {e}")
        import traceback
        print(f"[HYBRID_SEARCH] Full traceback:")
        print(traceback.format_exc())
        raise



async def _optimize_search_query(query_text: str) -> str:
    """Optimize query text for better search results using LLM.
    
    Takes verbose or complex query text and converts it into a concise,
    keyword-rich search query that maintains context and meaning.
    """
    if not llm:
        logger.warning("LLM not available for query optimization, using original text")
        return query_text
    
    # If query is already short and concise, return as-is
    if len(query_text) <= 200 and not any(keyword in query_text.lower() 
                                          for keyword in ['project scope', 'keywords:', 'aux_json:', 'next steps:']):
        return query_text
    
    try:
        print(f"[QUERY_OPTIMIZER] Optimizing query text...")
        
        prompt = f"""
        Clean and normalize this project description for search. Remove unnecessary formatting, metadata, and verbose explanations while keeping all coontent, context, key terms, acronyms, and domain-specific terminology intact.

        INPUT TEXT:
        {query_text}
        
        CLEANED QUERY:
        """
        
        messages = [
            SystemMessage(content="You clean and normalize text for search while preserving all content, context, key information and terminology."),
            HumanMessage(content=prompt)
        ]
        
        response = llm.invoke(messages)
        
        if not response or not getattr(response, 'content', None):
            logger.warning("LLM returned empty response for query optimization")
            return query_text
            
        optimized = response.content.strip()
        
        # Clean up the response - remove any extra formatting
        if optimized.startswith('"') and optimized.endswith('"'):
            optimized = optimized[1:-1]
        
        # Remove common prefixes that might be added
        prefixes_to_remove = [
            "optimized search query:",
            "search query:",
            "output:",
            "result:"
        ]
        
        optimized_lower = optimized.lower()
        for prefix in prefixes_to_remove:
            if optimized_lower.startswith(prefix):
                optimized = optimized[len(prefix):].strip()
                break
        
        # Ensure we have meaningful content
        if len(optimized) < 10 or optimized.lower() in ['none', 'n/a', 'not applicable']:
            logger.warning("Query optimization produced minimal result, using original")
            return query_text
        
        # Limit length to reasonable size
       #if len(optimized) > 500:
       #     optimized = optimized[:500].rsplit(' ', 1)[0]  # Cut at word boundary
        
        print(f"[QUERY_OPTIMIZER] Optimization successful: {len(query_text)} -> {len(optimized)} chars")
        return optimized
        
    except Exception as e:
        logger.error(f"Error optimizing search query: {e}")
        print(f"[QUERY_OPTIMIZER] Error: {e}, using original query")
        return query_text


async def hybrid_search_roms(query_text: str, top_k: int = 3) -> List[Dict[str, Any]]:
    """Perform hybrid search (text + vector) with query optimization.
    
    Cleans and optimizes the query text using LLM before searching to improve
    search relevance and match quality.
    
    Args:
        query_text: The search query (will be optimized)
        top_k: Number of results to return (default: 3)
        
    Returns:
        List of search results as dictionaries
    """
    # Ensure search client and embeddings are configured
    if not search_client or not embeddings:
        logger.error("Search client or embeddings not configured for hybrid search")
        raise RuntimeError("Search client or embeddings not configured")

    try:
        
        # Optimize query text for better search results
        optimized_query = await _optimize_search_query(query_text)
        
        print(f"[HYBRID_SEARCH] Optimized Query: '{optimized_query}'")
        
        # Generate embedding for the optimized query
        query_embedding = await embeddings.aembed_query(optimized_query)

        # Configure vector query
        vector_query = {
            "kind": "vector",
            "vector": query_embedding,
            "fields": "content_vector",
            "k": top_k,
        }
        
        # Perform hybrid search with optimized query
        search_results = search_client.search(
            search_text=optimized_query,
            vector_queries=[vector_query],
            top=top_k,
            include_total_count=True,
            search_mode="any"  # Use "any" for more flexible matching
        )

        # Convert results to list of dictionaries
        results: List[Dict[str, Any]] = []
        
        for i, result in enumerate(search_results):
            # Convert search result to dictionary, preserving all fields
            result_dict = dict(result)
            
            # Extract and normalize the score
            final_score = 0.0
            search_score_raw = result_dict.get('@search.score')
            score_raw = result_dict.get('score')
            
            if search_score_raw is not None:
                try:
                    final_score = float(search_score_raw)
                except (ValueError, TypeError) as e:
                    logger.error(f"Error converting @search.score: {e}")
                    final_score = 0.0
            elif score_raw is not None:
                try:
                    final_score = float(score_raw)
                except (ValueError, TypeError):
                    final_score = 0.0
            
            # Set the final score
            result_dict['score'] = final_score
            results.append(result_dict)
            
            # Log result details
            title = result_dict.get('title', 'NO_TITLE')[:50]
            project_id = result_dict.get('project_id', 'NO_ID')
            print(f"[HYBRID_SEARCH] Result #{i+1}: Score={final_score:.6f} | ID={project_id} | '{title}...'")

        if not results:
            logger.warning("Hybrid search completed but returned no results")
            print(f"[HYBRID_SEARCH] No results found with optimized query")
            return []

        # Sort by score descending
        results.sort(key=lambda x: x.get('score', 0.0), reverse=True)

        logger.info(f"Hybrid search returned {len(results)} results with optimized query")
        return results

    except Exception as e:
        logger.error(f"Hybrid search error: {e}")
        print(f"[HYBRID_SEARCH] CRITICAL ERROR: {e}")
        import traceback
        print(f"[HYBRID_SEARCH] Full traceback:")
        print(traceback.format_exc())
        raise

    
def clean_and_structure_text(text: str) -> str:
    """
    Use intelligent LLM to clean and structure text while preserving main content.
    Now uses reasoning-capable models with automatic complexity detection.
    """
    if not text or not text.strip():
        logger.warning("Empty text provided to clean_and_structure_text")
        return ""
    
    # Detect regions for complexity estimation
    regions = detect_regions_from_text(text)
    num_regions = len(regions) if regions else 1
    
    # Enhanced prompt with better structure and domain expertise
    system_prompt = """You are a senior Kaiser Permanente Business Analyst and ROM estimation expert with deep knowledge of:
- Healthcare IT systems (KPHC, KPCC, FS, KPMC, KPWA, etc.)
- Multi-region project complexity (NCAL, SCAL, CO, GA, HI, NW, MAS, WA)
- Enterprise project planning and cost estimation
- IT team structures and external vendor relationships

CRITICAL — VENDOR CLASSIFICATION:
- "Kaiser Permanente", "KP", "KPMC", "KPWA", "KPHC", "KPCC", "KP Digital", "KP IT",
  and ANY internal KP department, team, or affiliate are NEVER vendors.
- Vendors are ONLY external third-party companies contracted by KP (e.g., Accenture, Deloitte, Cognizant).

Your task: Transform raw project input into a concise, structured document optimized for ROM estimation.
Be precise and avoid repetition — every sentence must add unique value."""

    user_prompt = f"""Transform this raw project input into a polished, structured document ready for ROM estimation.

INSTRUCTIONS:
1. PRESERVE all explicit facts, requirements, and user's original intent. Never invent data.
2. ENRICH with domain context where appropriate (e.g., mention typical teams involved for this type of project)
3. STRUCTURE logically: Overview → Scope → Requirements → Constraints → Markets/Regions
4. IDENTIFY key entities: systems, teams, vendors, markets, integration points
5. FLAG any inferred information with [INFERRED: reason]

OUTPUT FORMAT:
Produce one coherent project description followed by:
- "Keywords:" line with comma-separated search terms (systems, teams, domains, technologies)
- Optional "AUX_JSON:" line with structured candidate fields for downstream extraction

RAW INPUT:
{text}

Transform this into a clear, ROM-ready project description:"""

    try:
        # Use intelligent LLM with auto complexity detection
        result = invoke_rom_llm(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            task_type="clean_text",
            input_text=text,
            num_regions=num_regions,
            max_tokens=4000,  # Allow room for reasoning tokens
            expect_json=False,
        )
        
        if result.get("success") and result.get("content"):
            logger.info(f"Text cleaned successfully (reasoning_effort={result.get('reasoning_effort', 'N/A')})")
            return result["content"].strip()
        else:
            logger.warning(f"LLM returned unsuccessful result: {result.get('error', 'unknown')}")
            return text
            
    except Exception as e:
        logger.error(f"Error cleaning text: {e}")
        return text  # Return original text if cleaning fails




def prescreen_input(processed_input: dict, files_uploaded_count: int = 0) -> Dict[str, Any]:
    """
    LLM-based prescreen of the user's processed input BEFORE searching for
    similar ROMs.  Catches obviously insufficient submissions (e.g. "See
    attached documents" with no file content, empty descriptions, etc.) and
    returns a personalized message telling the user exactly what is missing.

    Falls back to is_sufficient=True on any error so we never block the
    workflow due to a prescreen failure.

    Args:
        processed_input: dict from ROMInputData / ProcessedInput
        files_uploaded_count: number of files the user actually uploaded
                             (0 = no files selected in the form)

    Returns:
        {
            "is_sufficient": bool,
            "error_message": str | None,   # shown to the UI when insufficient
        }
    """
    FALLBACK_OK = {"is_sufficient": True, "error_message": None}

    try:
        # Build a compact representation
        pi = processed_input if isinstance(processed_input, dict) else (
            processed_input.dict() if hasattr(processed_input, "dict") else {}
        )

        files_content_str = (pi.get("files_content") or "").strip()
        summary = {
            "project_title": (pi.get("project_title") or "")[:200],
            "project_description": (pi.get("project_description") or "")[:500],
            "files_uploaded_count": files_uploaded_count,
            "has_files_content": bool(files_content_str),
            "files_content_length": len(files_content_str),
            "constraints": (pi.get("constraints") or "")[:200],
            "additional_info": (pi.get("additional_info") or pi.get("additional") or "")[:200],
            "in_scope": (pi.get("in_scope") or "")[:300],
            "out_scope": (pi.get("out_scope") or "")[:300],
            "risks": (pi.get("risks") or "")[:200],
            "markets": pi.get("markets") or [],
            "consolidated_text_length": len((pi.get("consolidated_text") or "").strip()),
        }

        system_prompt = (
            "You are a triage gate for a ROM (Rough Order of Magnitude) estimation system. "
            "Your job is to determine whether the user has provided ENOUGH real information "
            "to begin a ROM search and extraction.\n\n"
            "FLAG AS INSUFFICIENT when:\n"
            "- The project description says 'see attached' / 'refer to documents' / 'attached files' "
            "  but files_content is empty or very short (the files were not actually attached or failed to parse).\n"
            "- files_uploaded_count > 0 but has_files_content is false — the user uploaded files "
            "  but they could not be parsed (corrupted, unsupported format, empty content). "
            "  Mention this specifically in your recommendation so the user knows to re-upload or use a different file.\n"
            "- The description is only a title restatement or a single vague sentence with no "
            "  substantive detail about scope, systems, or work involved.\n"
            "- There is essentially NO actionable project information across ALL fields "
            "  (description, in_scope, constraints, additional_info, files_content, etc.).\n\n"
            "FLAG AS SUFFICIENT when:\n"
            "- There is at least a meaningful description OR substantial files_content.\n"
            "- Even a short description is fine if it names specific systems, teams, or deliverables.\n"
            "- Any non-trivial content in files_content counts (even if description is brief).\n\n"
            "Return ONLY valid JSON — no extra text."
        )

        user_prompt = (
            f"User submission summary:\n{json.dumps(summary, indent=2)}\n\n"
            "Decide whether there is enough information to proceed with ROM estimation.\n"
            "Return this JSON:\n"
            "{\n"
            '  "is_sufficient": true or false,\n'
            '  "missing": ["list of what is missing or problematic"],\n'
            '  "recommendation": "one personalized sentence telling the user what to do next"\n'
            "}"
        )

        print(f"[PRESCREEN_INPUT] Calling LLM to assess input quality...")
        result = invoke_rom_llm(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            task_type="prescreen",
            input_text=json.dumps(summary),
            reasoning_effort="low",
            max_tokens=400,
            expect_json=True,
        )

        if not result.get("success"):
            logger.warning(f"[PRESCREEN_INPUT] LLM call failed: {result.get('error')} — defaulting to sufficient")
            return FALLBACK_OK

        parsed = result.get("json")
        if not parsed:
            content = result.get("content", "")
            try:
                parsed = json.loads(clean_json_response(content))
            except Exception:
                logger.warning("[PRESCREEN_INPUT] Could not parse LLM response — defaulting to sufficient")
                return FALLBACK_OK

        is_sufficient = bool(parsed.get("is_sufficient", True))
        missing = parsed.get("missing", [])
        recommendation = parsed.get("recommendation", "")
        print(f"[PRESCREEN_INPUT] is_sufficient={is_sufficient}, missing={missing}, recommendation={recommendation}")

        if is_sufficient:
            return FALLBACK_OK

        # Build a user-friendly error message
        missing_bullets = "\n".join([f"  • {m}" for m in missing]) if missing else ""
        missing_header = ("What is missing:\n" + missing_bullets + "\n") if missing_bullets else ""
        error_message = (
            "The provided input does not contain enough detail to generate a reliable ROM estimate.\n"
            + missing_header
            + f"{recommendation}\n\n"
            + "Please try again with more details — for example:\n"
            + "  • Provide a substantive project description (not just 'see attached').\n"
            + "  • Upload the relevant documents (PPTX, XLSX, PDF, or PNG) through the file upload.\n"
            + "  • Include known scope items, affected markets/regions, and impacted IT systems."
        )
        return {"is_sufficient": False, "error_message": error_message}

    except Exception as e:
        logger.warning(f"[PRESCREEN_INPUT] Unexpected error: {e} — defaulting to sufficient")
        return FALLBACK_OK


def extract_structured_details(processed_input: str, similar_rom_list: Any) -> Dict[str, Any]:
    """
    Extract structured details by intelligently analyzing input against similar ROMs.
    Uses reasoning-capable LLM with automatic complexity detection.
    
    Key improvements:
    - Balances historical ROM data with current project specifics
    - Multi-region aware (detects and handles regional complexity)
    - Conservative augmentation (adds only clearly relevant items)
    """
    # Detect regions for complexity estimation
    regions = detect_regions_from_text(processed_input)
    num_regions = len(regions) if regions else 1
    has_similar_roms = bool(similar_rom_list)
    raw_context_size = len(json.dumps(similar_rom_list)) if similar_rom_list else 0
    similar_rom_json, rom_context_stats = _build_condensed_similar_rom_context(
        similar_rom_list,
        max_total_chars=12000,
        max_per_rom_chars=3500,
    )
    context_size = rom_context_stats.get("condensed_chars", 0)

    print(
        "[EXTRACT_DETAILS] Prompt sizes: "
        f"input={len(processed_input)}, similar_roms={len(similar_rom_json)}, "
        f"raw_context={raw_context_size}, condensed_context={context_size}, "
        f"retrieved={rom_context_stats.get('retrieved_count', 0)}, used={rom_context_stats.get('included_count', 0)}"
    )
    
    # Get reference context for LLM
    reference_context = reference_data_manager.get_reference_context_for_llm([])
    
    # Enhanced system prompt with better domain expertise
    system_prompt = """You are a senior Kaiser Permanente Business Analyst with 15+ years experience in:
- ROM estimation for enterprise healthcare IT projects
- Multi-region project planning (NCAL, SCAL, CO, GA, HI, NW, MAS, WA)
- KP systems portfolio (KPHC, KPCC, FS, KPMC, KPWA, etc.)
- External vendor management and IT team coordination

CRITICAL — VENDOR CLASSIFICATION:
- "Kaiser Permanente", "KP", "KPMC", "KPWA", "KPHC", "KPCC", "KP Digital", "KP IT",
  "HPSQE", "Natl-SMG", "Natl-PM", and ANY internal KP entity are NEVER vendors.
- Only list truly EXTERNAL third-party companies as vendors (e.g., Accenture, Deloitte).
- If no external vendors are involved, return an empty vendors list.

CRITICAL — CONCISENESS & QUALITY:
- Assumptions: Be concise and non-redundant. Each must be specific and testable.
  Follow KP estimation best practice: state WHAT is assumed, WHY it matters, and its IMPACT on cost.
  Fewer well-written assumptions are better than many vague ones.
- Issues & Risks: Be concise. Each must identify the risk, its likelihood, and potential impact.
  Do NOT repeat scope items as risks. Focus on cost/schedule/delivery risks.
  Eliminate redundancy — combine related risks rather than listing separately.
- Scope: In-scope items must be concrete deliverables, not restatements of the overview.
  Out-of-scope must be explicit exclusions the reader might otherwise expect.
- Overview: 2-3 sentences max. No filler.

GENERAL GUIDELINES:
1. BALANCE historical data with current project specifics - never blindly copy from similar ROMs
2. PRIORITIZE explicit requirements from the project input over inferred items
3. BE CONSERVATIVE - only augment with clearly relevant items from similar ROMs
4. DEDUPLICATE and use canonical team names
5. RETURN valid JSON only - no commentary or markdown"""

    user_prompt = f"""Extract and structure project details for ROM estimation.

ANALYSIS APPROACH:
1. START with the PROJECT INPUT as the primary source of truth
2. USE similar ROMs as reference for:
   - Typical team involvement for this type of project
   - Common assumptions and risks
   - Scope items that may be missing
3. AUGMENT intelligently:
   - If input mentions 2 teams but project type typically needs 10, add the missing teams
   - If common risks for this project type are missing, add them
   - BUT: Don't add generic items from similar ROMs that don't fit this specific project
4. REGIONAL AWARENESS:
   - Detected regions: {regions if regions else 'Not specified - assume National'}
   - Include region-specific systems and teams as needed

PROJECT INPUT:
{processed_input}

SIMILAR ROM REFERENCES ({rom_context_stats.get('included_count', 0)} of {rom_context_stats.get('retrieved_count', 0)} ROMs used; condensed from {rom_context_stats.get('raw_chars', 0)} to {rom_context_stats.get('condensed_chars', 0)} chars):
{similar_rom_json}

{reference_context}

OUTPUT SCHEMA (return exactly this JSON structure):
{{
    "overview": "Concise project overview (2-3 sentences)",
    "overview_details": {{
        "initiative": "Project initiative/program name",
        "intake": "Intake reference if available",
        "narrative": "Detailed narrative explaining the project context and goals"
    }},
    "scope": {{
        "in_scope": ["Specific deliverable or capability 1", "..."],
        "out_of_scope": ["Explicit exclusion 1", "..."]
    }},
    "assumptions": ["Assumption 1 - specific and testable", "..."],
    "issues_and_risks": ["Risk 1 with potential impact", "..."],
    "vendors": ["External vendor name only — NEVER list KP/KPMC/internal teams here", "..."],
    "markets": ["Market/Region 1", "..."],
    "it_teams": ["IT Team 1", "..."],
    "application_teams": ["Application Team 1", "..."],
    "deployment_model": "Deployment approach description",
    "confidence_level": "XX%" 
}}

Return ONLY the JSON object, no additional text."""

    try:
        # Use intelligent LLM with auto complexity detection
        print(f"[EXTRACT_DETAILS] Calling invoke_rom_llm with task_type=extract_details")
        print(f"[EXTRACT_DETAILS] Input length={len(processed_input)}, similar_roms={len(similar_rom_list) if similar_rom_list else 0}, regions={num_regions}")
        
        # Use moderate token limit - extraction doesn't need heavy reasoning
        result = invoke_rom_llm(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            task_type="extract_details",
            input_text=processed_input,
            context_size=context_size,
            has_similar_roms=has_similar_roms,
            num_regions=num_regions,
            reasoning_effort="low",  # Force low - extraction is straightforward
            max_tokens=8000,
            expect_json=True,
            temperature=0,  # Deterministic extraction for consistency
        )
        
        print(f"[EXTRACT_DETAILS] LLM result: success={result.get('success')}, content_len={len(result.get('content', '') or '')}")
        print(f"[EXTRACT_DETAILS] Result keys: {list(result.keys())}")
        print(f"[EXTRACT_DETAILS] finish_reason={result.get('finish_reason')}, reasoning_tokens={result.get('reasoning_tokens')}")
        
        # Check for empty content even on "success"
        if result.get("success") and not result.get("content"):
            logger.warning(f"LLM returned success but empty content (finish_reason={result.get('finish_reason')})")
            print(f"[EXTRACT_DETAILS] Empty content despite success - likely token exhaustion")
            return {}
        
        if result.get("success"):
            # Try to get parsed JSON first
            if result.get("json"):
                logger.info(f"Details extracted successfully (reasoning_effort={result.get('reasoning_effort', 'N/A')}, regions={num_regions})")
                print(f"[EXTRACT_DETAILS] Returning parsed JSON with {len(result['json'])} keys")
                reviewed = review_extracted_details(result["json"])
                reviewed["_estimation_trace"] = {
                    "kb_retrieved": rom_context_stats.get("retrieved_count", 0),
                    "kb_used": rom_context_stats.get("included_count", 0),
                    "kb_raw_chars": rom_context_stats.get("raw_chars", 0),
                    "kb_condensed_chars": rom_context_stats.get("condensed_chars", 0),
                    "phase": "extract_details",
                }
                return reviewed
            
            # Fallback to parsing content
            if result.get("content"):
                try:
                    cleaned = clean_json_response(result["content"])
                    parsed = json.loads(cleaned)
                    print(f"[EXTRACT_DETAILS] Parsed content as JSON with {len(parsed)} keys")
                    reviewed = review_extracted_details(parsed)
                    reviewed["_estimation_trace"] = {
                        "kb_retrieved": rom_context_stats.get("retrieved_count", 0),
                        "kb_used": rom_context_stats.get("included_count", 0),
                        "kb_raw_chars": rom_context_stats.get("raw_chars", 0),
                        "kb_condensed_chars": rom_context_stats.get("condensed_chars", 0),
                        "phase": "extract_details",
                    }
                    return reviewed
                except json.JSONDecodeError as e:
                    logger.warning(f"Failed to parse extracted details JSON: {e}")
                    print(f"[EXTRACT_DETAILS] JSON parse FAILED: {e}")
                    print(f"[EXTRACT_DETAILS] Raw content: {result.get('content', '')[:500]}...")
                    repaired = _repair_json_with_llm(
                        result.get("content", ""),
                        schema_hint=(
                            '{"overview":"...","overview_details":{},"scope":{"in_scope":[],"out_of_scope":[]},'
                            '"assumptions":[],"issues_and_risks":[],"vendors":[],"markets":[],"it_teams":[],'
                            '"application_teams":[],"deployment_model":"...","confidence_level":"..."}'
                        ),
                    )
                    if repaired:
                        print("[EXTRACT_DETAILS] JSON repair succeeded via LLM")
                        reviewed = review_extracted_details(repaired)
                        reviewed["_estimation_trace"] = {
                            "kb_retrieved": rom_context_stats.get("retrieved_count", 0),
                            "kb_used": rom_context_stats.get("included_count", 0),
                            "kb_raw_chars": rom_context_stats.get("raw_chars", 0),
                            "kb_condensed_chars": rom_context_stats.get("condensed_chars", 0),
                            "phase": "extract_details",
                            "json_repaired": True,
                        }
                        return reviewed
                    return {}
        
        logger.warning(f"LLM returned unsuccessful result: {result.get('error', 'unknown')}")
        print(f"[EXTRACT_DETAILS] LLM FAILED: {result.get('error', 'unknown')}")
        return {}
            
    except Exception as e:
        logger.error(f"Error extracting structured details: {e}")
        print(f"[EXTRACT_DETAILS] EXCEPTION: {e}")
        import traceback
        traceback.print_exc()
        return {}


# ── Internal KP entities that must NEVER appear in the vendors list ──
_KP_INTERNAL_NAMES = {
    "kaiser permanente", "kp", "kpmc", "kpwa", "kphc", "kpcc", "kp digital",
    "kp it", "kpit", "hpsqe", "natl-smg", "natl-pm", "foundation system", "fs",
    "healthconnect", "claims center", "kp online", "kp.org", "kpd",
    "kaiser", "permanente", "national it", "regional it", "kp telehealth",
}


def _is_kp_internal(name: str) -> bool:
    """Return True if the name looks like an internal KP entity, not an external vendor."""
    lower = name.lower().strip()
    # Exact match
    if lower in _KP_INTERNAL_NAMES:
        return True
    # Prefix / substring match (catches "KP Health Plan", "Kaiser Foundation", etc.)
    if any(lower.startswith(p) for p in ("kp ", "kp-", "kaiser ", "kpmc ", "kpwa ")):
        return True
    if "kaiser permanente" in lower or "kaiser foundation" in lower:
        return True
    return False


def review_extracted_details(details: Dict[str, Any]) -> Dict[str, Any]:
    """
    Post-extraction quality gate — fast, deterministic (no LLM call).
    Fixes common issues the LLM still produces:
      1. KP internal entities listed as vendors
      2. Duplicate / near-duplicate assumptions, risks, scope items
      3. Overly long lists (trim to best-practice caps)
    Returns the cleaned dict (mutates nothing externally).
    """
    import copy
    d = copy.deepcopy(details)

    # ── 1. Scrub vendors ──
    raw_vendors = d.get("vendors", [])
    clean_vendors = [v for v in raw_vendors if v and not _is_kp_internal(v)]
    if len(clean_vendors) != len(raw_vendors):
        removed = set(raw_vendors) - set(clean_vendors)
        print(f"[REVIEW_QA] Removed internal KP entities from vendors: {removed}")
    d["vendors"] = clean_vendors

    # ── 2. Deduplicate lists (case-insensitive) ──
    def _dedup(lst):
        seen, out = set(), []
        for item in lst:
            key = item.strip().lower()
            if key and key not in seen:
                seen.add(key)
                out.append(item.strip())
        return out

    for field in ("assumptions", "issues_and_risks", "it_teams", "application_teams"):
        if field in d and isinstance(d[field], list):
            before = len(d[field])
            d[field] = _dedup(d[field])
            if len(d[field]) != before:
                print(f"[REVIEW_QA] Deduped {field}: {before} -> {len(d[field])}")

    # Dedup scope sub-lists
    scope = d.get("scope", {})
    for key in ("in_scope", "out_of_scope"):
        if key in scope and isinstance(scope[key], list):
            scope[key] = _dedup(scope[key])

    # ── 3. Log quality summary ──
    print(f"[REVIEW_QA] vendors={len(d.get('vendors',[]))}, "
          f"assumptions={len(d.get('assumptions',[]))}, "
          f"risks={len(d.get('issues_and_risks',[]))}, "
          f"it_teams={len(d.get('it_teams',[]))}, "
          f"app_teams={len(d.get('application_teams',[]))}")

    return d


def prescreen_extracted_details(details: Dict[str, Any]) -> Dict[str, Any]:
    """
    Use the LLM to assess whether the extracted details contain enough relevant
    context to proceed to ROM estimation review.

    The check is intentionally lenient: only flag as insufficient when the
    details are clearly generic placeholders with no meaningful project-specific
    information.  We do NOT validate correctness — the user handles that in
    the review step.

    Falls back to is_sufficient=True on any error so we never block the
    workflow due to a prescreen failure.

    Returns:
        {
            "is_sufficient": bool,
            "message": str | None,    # shown to the UI when insufficient
            "guidance": str | None,   # tips for improvement shown to the UI
        }
    """
    FALLBACK_SUFFICIENT = {"is_sufficient": True, "message": None, "guidance": None}

    try:
        # Build a compact summary of the extracted details for the LLM
        scope = details.get("scope") or {}
        summary = {
            "overview": (details.get("overview") or "")[:400],
            "in_scope_count": len(scope.get("in_scope") or []),
            "in_scope_sample": (scope.get("in_scope") or [])[:3],
            "out_of_scope_count": len(scope.get("out_of_scope") or []),
            "assumptions_count": len(details.get("assumptions") or []),
            "assumptions_sample": (details.get("assumptions") or [])[:2],
            "it_teams": details.get("it_teams") or [],
            "markets": details.get("markets") or [],
            "issues_and_risks_count": len(details.get("issues_and_risks") or []),
            "vendors": details.get("vendors") or [],
        }

        system_prompt = (
            "You are a quality-gate reviewer for ROM (Rough Order of Magnitude) estimation. "
            "Your only job is to decide whether the extracted project details contain ENOUGH "
            "relevant, project-specific information for a human reviewer to start assessing "
            "a ROM estimate.\n\n"
            "IMPORTANT RULES:\n"
            "- Be LENIENT. Only mark as insufficient if the details are clearly generic "
            "  placeholders (e.g., empty scope, only boilerplate assumptions, no real IT teams "
            "  or markets identified, overview is just a document title or 'see attached').\n"
            "- If there is any meaningful project-specific content extracted, mark as sufficient.\n"
            "- You are NOT checking correctness — the user will review accuracy.\n"
            "- Return ONLY valid JSON, no extra text."
        )

        user_prompt = (
            f"Extracted details summary:\n{json.dumps(summary, indent=2)}\n\n"
            "Assess whether these details have enough project-specific context to proceed "
            "to review. Answer with this exact JSON:\n"
            "{\n"
            '  "is_sufficient": true or false,\n'
            '  "reason": "one sentence explanation"\n'
            "}\n\n"
            "Only return false if the details are clearly generic with no useful project "
            "context (e.g., empty scope, boilerplate-only content, no real teams or markets)."
        )

        print(f"[PRESCREEN] Calling LLM to assess extraction quality...")
        result = invoke_rom_llm(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            task_type="prescreen",
            input_text=json.dumps(summary),
            reasoning_effort="low",
            max_tokens=300,
            expect_json=True,
        )

        if not result.get("success"):
            logger.warning(f"[PRESCREEN] LLM call failed: {result.get('error')} — defaulting to sufficient")
            return FALLBACK_SUFFICIENT

        # Parse the response
        parsed = result.get("json")
        if not parsed:
            content = result.get("content", "")
            try:
                parsed = json.loads(clean_json_response(content))
            except Exception:
                logger.warning(f"[PRESCREEN] Could not parse LLM response — defaulting to sufficient")
                return FALLBACK_SUFFICIENT

        is_sufficient = bool(parsed.get("is_sufficient", True))
        reason = parsed.get("reason", "")
        print(f"[PRESCREEN] is_sufficient={is_sufficient}, reason={reason}")

        if is_sufficient:
            return {"is_sufficient": True, "message": None, "guidance": None}

        message = (
            "The extracted details appear too generic to generate a reliable ROM estimate. "
            f"{reason} "
            "Please review the details below and consider resubmitting with more context."
        )
        guidance = (
            "Tips for a successful ROM estimate:\n"
            "• Provide a detailed project description — avoid 'see attached document' as the only description.\n"
            "• Upload relevant documents: Product Launch Packages, Business Requirements, "
            "Architecture diagrams, or prior ROM spreadsheets.\n"
            "• Explicitly list known in-scope items, affected markets/regions, and impacted IT systems.\n"
            "• Include any known constraints, risks, or assumptions in the input form.\n"
            "• The more context provided, the more accurate and complete the ROM estimate will be."
        )
        return {"is_sufficient": False, "message": message, "guidance": guidance}

    except Exception as e:
        logger.warning(f"[PRESCREEN] Unexpected error: {e} — defaulting to sufficient")
        return FALLBACK_SUFFICIENT


def generate_detailed_rom(extracted_details: Dict[str, Any], similar_roms: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Generate detailed ROM breakdown with intelligent reasoning.
    Uses reasoning-capable LLM with high effort for complex cost estimation.
    
    Key improvements:
    - Multi-region aware with proper system segmentation
    - Confidence-level appropriate estimation ranges
    - Historical ROM calibration with current project specifics
    - Automatic team consolidation and deduplication
    """
    # Extract markets for complexity estimation
    markets = extracted_details.get("markets", [])
    if isinstance(markets, str):
        markets = [m.strip() for m in markets.split(",")]
    num_regions = len(markets) if markets else 1
    
    has_similar_roms = bool(similar_roms)
    similar_rom_context, rom_context_stats = _build_condensed_similar_rom_context(
        similar_roms,
        max_total_chars=12000,
        max_per_rom_chars=3500,
    )
    context_size = rom_context_stats.get("condensed_chars", 0)
    input_text = json.dumps(extracted_details)
    
    # Get reference context
    reference_context = reference_data_manager.get_reference_context_for_llm([])
    
    # Enhanced system prompt for ROM generation (always use high reasoning for cost estimation)
    system_prompt = """You are a senior Kaiser Permanente Financial Analyst and ROM estimation expert with 20+ years experience in:
- Enterprise IT project cost estimation and budgeting
- Multi-region healthcare IT deployments
- KP systems portfolio costs (KPHC ~$X00K-$XM, KPCC ~$X00K, FS ~$X00K, KPWA ~$X00K-$XM)
- External vendor rate structures and team capacity planning
- Confidence-level based estimation ranges

CRITICAL — VENDOR CLASSIFICATION:
- KP, KPMC, KPWA, KPHC, KPCC, KP Digital, HPSQE, Natl-SMG, Natl-PM are INTERNAL teams, never vendors.
- In estimating_assumptions, refer to these as "teams" or "application teams", not vendors.

CRITICAL — ESTIMATING ASSUMPTIONS QUALITY:
- Each line item's estimating_assumptions should be CONCISE — prefer 1-2 sentences but add more if the scope genuinely requires it.
- State: what the team will do, basis of estimate, and key dependencies.
- Do NOT repeat the team name or project overview in assumptions.

ESTIMATION PHILOSOPHY:
1. ROM is a ROUGH estimate - use confidence level to set appropriate ranges
2. Historical ROMs are CALIBRATION data, not exact templates
3. Project specifics may justify deviation from historical averages
4. Multi-region projects compound costs (not just linear addition)
5. Mandatory teams (HPSQE, Natl-SMG, Natl-PM) are ALWAYS required

RETURN ONLY VALID JSON - no commentary, no markdown."""

    user_prompt = f"""Generate a detailed ROM cost breakdown for this project.

ESTIMATION APPROACH:
1. ANALYZE the project scope, complexity, and regional requirements
2. CALIBRATE against similar historical ROMs (but don't copy blindly)
3. ADJUST for project-specific factors:
   - Confidence level: {extracted_details.get('confidence_level', '50%')} (lower = wider range acceptable)
   - Regions: {markets if markets else 'National/Enterprise'}
   - Complexity indicators: integration points, number of systems, vendor involvement
4. APPLY team consolidation rules (normalize aliases, deduplicate)
5. ENSURE mandatory teams are included

PROJECT DETAILS:
{json.dumps(extracted_details, indent=2)}

SIMILAR ROMS FOR CALIBRATION ({rom_context_stats.get('included_count', 0)} of {rom_context_stats.get('retrieved_count', 0)} references used; condensed from {rom_context_stats.get('raw_chars', 0)} to {rom_context_stats.get('condensed_chars', 0)} chars):
{similar_rom_context if similar_roms else 'None - use domain expertise for baseline estimates'}

{reference_context}

TEAM CONSOLIDATION RULES:
- KP Digital/KPD/Kaiser Permanente Digital → "KP Digital"
- KPWA variants (M&B/Premier/KPHC/Digital) → "KPWA" with combined scope in assumptions
- CM/TMS → "KPMC" (note legacy system if applicable)
- Foundation System → "FS"
- Claims Center → "KPCC"
- HealthConnect → "KPHC"
- REMOVE non-IT: NBA, Sales, Marketing, Rev Cycle, Delta Dental, Incomm, Optum, Harrington Health
- REMEMBER: All teams listed above are INTERNAL KP teams, never vendors.

MANDATORY TEAMS (ALWAYS INCLUDE):
- HPSQE (HPTS Testing) - typically $50K-$200K
- Natl-SMG (IT Solution Management) - typically $25K-$100K  
- Natl-PM (Program Management) - typically $50K-$150K

OUTPUT SCHEMA:
{{
    "items": [
        {{
            "s_no": "1",
            "application_team": "Team Name (canonical)",
            "high_level_rom_k": "$XXXk",
            "estimating_assumptions": "Concise: what will be done, effort basis, key dependencies. Prefer 1-2 sentences, more if genuinely needed."
        }}
    ],
    "total_cost": "$X,XXXk or $X.XM"
}}

Generate ROM with realistic estimates calibrated to KP project history. Return ONLY the JSON object."""

    try:
        # Use intelligent LLM - medium reasoning for balance of quality and speed
        result = invoke_rom_llm(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            task_type="generate_rom",
            input_text=input_text,
            context_size=context_size,
            has_similar_roms=has_similar_roms,
            num_regions=num_regions,
            reasoning_effort="medium",  # Medium for speed - high is too slow
            max_tokens=10000,  # Allow room for reasoning tokens
            expect_json=True,
            temperature=0,  # Deterministic ROM generation for consistency
        )
        
        if result.get("success"):
            # Try to get parsed JSON first
            rom_data = result.get("json")
            if not rom_data and result.get("content"):
                try:
                    cleaned = clean_json_response(result["content"])
                    rom_data = json.loads(cleaned)
                except json.JSONDecodeError as e:
                    logger.warning(f"Failed to parse detailed ROM JSON: {e}")
                    return {"items": [], "total_cost": "TBD"}
            
            if rom_data and "items" in rom_data:
                # Validate and ensure mandatory teams are present
                rom_data["items"] = reference_data_manager.ensure_mandatory_teams(rom_data["items"])
                logger.info(f"ROM generated with {len(rom_data['items'])} teams (reasoning_effort=medium, regions={num_regions})")
                return rom_data
        
        logger.warning(f"LLM returned unsuccessful result: {result.get('error', 'unknown')}")
        return {"items": [], "total_cost": "TBD"}
            
    except Exception as e:
        logger.error(f"Error generating detailed ROM: {e}")
        return {"items": [], "total_cost": "TBD"}


def _truncate_text(text: str, max_len: int) -> str:
    if not text:
        return ""
    if len(text) <= max_len:
        return text
    return text[:max_len].rsplit(" ", 1)[0] + "..."


def _to_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if v and str(v).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _dedupe_keep_order(values: List[str], max_items: int) -> List[str]:
    seen = set()
    output: List[str] = []
    for value in values:
        key = value.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        output.append(value.strip())
        if len(output) >= max_items:
            break
    return output


def _parse_similar_rom_item(raw_item: Any) -> Dict[str, Any]:
    if isinstance(raw_item, dict):
        return raw_item
    if isinstance(raw_item, str):
        try:
            parsed = json.loads(raw_item)
            return parsed if isinstance(parsed, dict) else {"raw_text": raw_item}
        except Exception:
            return {"raw_text": raw_item}
    return {"raw_text": str(raw_item)}


def _build_business_focused_lineage(
    input_chars: int,
    kb_rom_count: int,
    extracted_details: Optional[dict] = None,
    teams_count: int = 0,
    total_cost: str = "TBD",
    line_items: int = 0,
    review_note: str = "No rewrite loop needed",
    influence_text: Optional[str] = None,
    project_title: str = "this project",
    confidence_level: str = "N/A",
) -> str:
    """
    Build personalized, decision-oriented lineage text explaining how ROM was determined.

    Output avoids technical internals and focuses on decision-making insights:
    what drove cost, where uncertainty remains, and what leaders should validate.
    """
    if not influence_text:
        influence_text = (
            "Input scope drove baseline costs; similar projects calibrated team mix and risk assumptions; "
            "KP healthcare governance rules shaped vendor and internal-team requirements."
        )

    team_signal = f"{teams_count} delivery team(s)" if teams_count else "cross-functional delivery teams"
    line_item_signal = f"{line_items} scoped cost component(s)" if line_items else "scoped delivery components"

    # Build concise, personalized lineage sections
    lineage_parts = [
        "**How This Estimate Was Determined**\n\n",
        f"For **{project_title}**, the estimate was built from your stated scope and calibrated with {kb_rom_count} selected similar ROM(s). "
        f"Sizing assumptions were translated into {line_item_signal} across {team_signal}, then priced using internal benchmarks and market-informed effort patterns.\n\n",
        "**Decision Drivers**\n\n",
        f"Primary ROM: **{total_cost}**. Largest drivers are team mix, dependency coordination, compliance/governance obligations, and rollout complexity. "
        f"This estimate is positioned at a **{confidence_level}% confidence target** and assumes planned staffing availability and stable delivery sequencing.\n\n",
        "**Key Decision Insights**\n\n",
        f"{influence_text} {review_note}. Before commitment, validate scope boundaries, dependency ownership, and any vendor or compliance constraints most likely to shift timeline or cost.",
    ]

    lineage = "".join(lineage_parts)

    # Cap at ~200 words
    words = lineage.split()
    if len(words) > 200:
        lineage = " ".join(words[:200]) + "..."

    return lineage


def _build_condensed_similar_rom_context(
    similar_rom_list: Any,
    max_total_chars: int = 12000,
    max_per_rom_chars: int = 3500,
) -> Tuple[str, Dict[str, int]]:
    """Build compact, deduplicated similar-ROM context for prompts."""
    if not similar_rom_list:
        return "None available - use domain knowledge only", {
            "retrieved_count": 0,
            "included_count": 0,
            "raw_chars": 0,
            "condensed_chars": 0,
            "truncated_count": 0,
        }

    raw_chars = len(json.dumps(similar_rom_list))
    retrieved_count = len(similar_rom_list)
    truncated_count = 0
    included_count = 0
    current_total = 0
    blocks: List[str] = []

    for idx, raw_item in enumerate(similar_rom_list, start=1):
        parsed = _parse_similar_rom_item(raw_item)

        project = parsed.get("project", {}) if isinstance(parsed.get("project"), dict) else {}
        overview = parsed.get("overview", {}) if isinstance(parsed.get("overview"), dict) else {}
        scope = parsed.get("scope", {}) if isinstance(parsed.get("scope"), dict) else {}
        entities = parsed.get("consolidated_entities", {}) if isinstance(parsed.get("consolidated_entities"), dict) else {}

        title = (
            project.get("title")
            or parsed.get("title")
            or parsed.get("project_title")
            or "Untitled reference"
        )
        narrative = _truncate_text(
            (overview.get("narrative") or parsed.get("description") or parsed.get("raw_text") or ""),
            300,
        )

        markets = _dedupe_keep_order(
            _to_list(parsed.get("markets")) + _to_list(entities.get("markets")),
            max_items=4,
        )
        it_teams = _dedupe_keep_order(
            _to_list(parsed.get("application_teams")) + _to_list(entities.get("it_teams")),
            max_items=6,
        )
        scope_in = _dedupe_keep_order(_to_list(scope.get("in_scope")), max_items=3)
        assumptions = _dedupe_keep_order(_to_list(parsed.get("assumptions")), max_items=3)
        risks = _dedupe_keep_order(_to_list(parsed.get("issues_and_risks")), max_items=3)
        deployment_model = parsed.get("deployment_model") or entities.get("deployment_model") or ""
        confidence = parsed.get("confidence_level") or entities.get("confidence_level") or ""

        compact = {
            "reference_rank": idx,
            "title": _truncate_text(str(title), 120),
            "markets": markets,
            "deployment_model": _truncate_text(str(deployment_model), 100) if deployment_model else "",
            "confidence_level": str(confidence) if confidence else "",
            "scope_in_sample": scope_in,
            "assumptions_sample": assumptions,
            "risks_sample": risks,
            "it_teams_sample": it_teams,
            "key_context": narrative,
        }

        piece = json.dumps(compact, ensure_ascii=False)
        if len(piece) > max_per_rom_chars:
            truncated_count += 1
            compact["key_context"] = _truncate_text(compact.get("key_context", ""), 180)
            compact["assumptions_sample"] = compact.get("assumptions_sample", [])[:2]
            compact["risks_sample"] = compact.get("risks_sample", [])[:2]
            compact["it_teams_sample"] = compact.get("it_teams_sample", [])[:4]
            piece = json.dumps(compact, ensure_ascii=False)

        prospective_total = current_total + len(piece) + 1
        if prospective_total > max_total_chars:
            break

        blocks.append(piece)
        current_total = prospective_total
        included_count += 1

    if not blocks:
        return "None available - use domain knowledge only", {
            "retrieved_count": retrieved_count,
            "included_count": 0,
            "raw_chars": raw_chars,
            "condensed_chars": 0,
            "truncated_count": truncated_count,
        }

    condensed_text = "\n".join(blocks)
    return condensed_text, {
        "retrieved_count": retrieved_count,
        "included_count": included_count,
        "raw_chars": raw_chars,
        "condensed_chars": len(condensed_text),
        "truncated_count": truncated_count,
    }




def generate_summary_rom(detailed_rom: Dict[str, Any], extracted_details: Dict[str, Any]) -> Dict[str, Any]:
    """
    Generate executive summary ROM for leadership review.
    Uses medium reasoning effort for synthesis and presentation.
    """
    # Prepare fallback response
    fallback = {
        "name": extracted_details.get('overview', 'Project')[:50],
        "rom_confidence_level": detailed_rom.get('total_cost', 'TBD'),
        "executive_summary": "Summary ROM could not be generated."
    }
    
    # Calculate metrics for the summary
    items = detailed_rom.get('items', [])
    num_teams = len(items)
    total_cost = detailed_rom.get('total_cost', 'TBD')
    
    # Extract team categories for summary
    team_names = [item.get('application_team', '') for item in items]
    
    system_prompt = """You are a senior Kaiser Permanente Executive presenting ROM estimates to IT leadership.
Your summaries are:
- CONCISE and professional (2-3 short paragraphs max, ~150-250 words total)
- ACTIONABLE with clear impact assessment and next steps
- EXECUTIVE-READY — no jargon, no filler, no repetition of line-item details
- STRUCTURED: paragraph 1 = business context & impact, paragraph 2 = cost summary & key drivers, paragraph 3 = risks & next steps

NOTE: KP, KPMC, and all internal KP entities are internal teams, never referred to as vendors.

Return ONLY valid JSON - no markdown, no commentary."""

    user_prompt = f"""Generate an executive summary ROM for leadership review.

PROJECT CONTEXT:
- Overview: {extracted_details.get('overview', 'Enterprise IT Project')}
- Confidence Level: {extracted_details.get('confidence_level', '50%')}
- Markets/Regions: {extracted_details.get('markets', ['National'])}

ROM BREAKDOWN:
- Total Teams: {num_teams}
- Total Cost: {total_cost}
- Teams Involved: {', '.join(team_names[:10])}{'...' if len(team_names) > 10 else ''}

DETAILED ITEMS:
{json.dumps(items[:15], indent=2)}{'...(additional items)' if len(items) > 15 else ''}

OUTPUT SCHEMA:
{{
    "name": "Project/Initiative Name",
    "rom_confidence_level": "{total_cost}",
    "executive_summary": "Concise — aim for ~150 words but can be longer if needed. Paragraph 1: business context and impact (High/Medium/Low). Paragraph 2: total cost and top 3-4 cost drivers. Paragraph 3: key risks and recommended next steps. No line-item repetition. Prefer brevity."
}}

Generate executive summary. Return ONLY the JSON object."""

    try:
        # Use intelligent LLM with low reasoning - summary is straightforward
        result = invoke_rom_llm(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            task_type="generate_summary",
            input_text=json.dumps(extracted_details),
            context_size=len(json.dumps(detailed_rom)),
            reasoning_effort="low",  # Summary is straightforward
            max_tokens=4000,  # Allow room for reasoning tokens
            expect_json=True,
            temperature=0,  # Deterministic output for consistency
        )
        
        if result.get("success"):
            # Try to get parsed JSON first
            summary_data = result.get("json")
            if not summary_data and result.get("content"):
                try:
                    cleaned = clean_json_response(result["content"])
                    summary_data = json.loads(cleaned)
                except json.JSONDecodeError as e:
                    logger.warning(f"Failed to parse summary ROM JSON: {e}")
                    return fallback
            
            if summary_data:
                logger.info(f"Summary ROM generated (reasoning_effort={result.get('reasoning_effort', 'medium')})")
                return summary_data
        
        logger.warning(f"LLM returned unsuccessful result: {result.get('error', 'unknown')}")
        return fallback
            
    except Exception as e:
        logger.error(f"Error generating summary ROM: {e}")
        return fallback


def incorporate_user_feedback2(current_data: Dict[str, Any], feedback: str) -> Dict[str, Any]:
    """
    Incorporate arbitrary user feedback into ROM data structure
    Handles any change request type: removals, additions, text changes, etc.
    """

    if not llm:
        logger.error("LLM not initialized, returning original data")
        return current_data
        
    try:
        # Deep copy to avoid modifying input
        import copy
        result_data = copy.deepcopy(current_data)
        
        # Log feedback for debugging
        print(f"[FEEDBACK_PROCESSOR] Processing feedback: '{feedback}'")
        
        # Determine data structure type for targeted prompting
        data_type = "unknown"
        if "overview" in result_data and "scope" in result_data:
            data_type = "extracted_details"
            print(f"[FEEDBACK_PROCESSOR] Data type: extracted_details")
            print(f"[FEEDBACK_PROCESSOR] Before changes - Keys: {list(result_data.keys())}")
            if "vendors" in result_data:
                print(f"[FEEDBACK_PROCESSOR] Before - Vendors: {result_data['vendors']}")
            if "application_teams" in result_data:
                print(f"[FEEDBACK_PROCESSOR] Before - Teams count: {len(result_data['application_teams'])}")
                
        elif "items" in result_data:
            data_type = "detailed_rom"
            print(f"[FEEDBACK_PROCESSOR] Data type: detailed_rom")
            print(f"[FEEDBACK_PROCESSOR] Before changes - Items count: {len(result_data.get('items', []))}")
        

        # Enhanced prompt for better feedback processing
        prompt = f"""
        You are a data processor that updates structured project information based on user feedback.
        
        DATA TYPE: {data_type}
        
        CURRENT DATA STRUCTURE:
        {json.dumps(result_data, indent=2)}

        USER FEEDBACK:
        {feedback}

        Instructions:
        1. Carefully analyze the user feedback to identify SPECIFIC changes requested
        2. Apply these changes EXACTLY as requested:
           - REMOVALS: "Remove vendor Kaiser Permanente" -> Remove "Kaiser Permanente" from vendors array
           - REMOVALS: "Remove teams BASE, CDW, Env, PKCC, MBE" -> Remove these exact team names from application_teams array
           - ADDITIONS: "Add vendor Microsoft" -> Add "Microsoft" to vendors array
           - TEXT UPDATES: "Change overview to focus on X" -> Update overview text content
           - SCOPE CHANGES: "Add X to in-scope" -> Add to scope.in_scope array
        3. Be PRECISE with removals - match exact names mentioned in feedback
        4. Keep the exact same JSON structure and field names
        5. Make ONLY the changes explicitly requested by the user
        6. Return ONLY the updated JSON with no additional text or explanations

        CRITICAL for removals:
        - If feedback says "Remove vendor 'Kaiser Permanente'" -> remove any vendor containing "Kaiser Permanente"
        - If feedback says "Remove teams BASE, CDW, Env, PKCC, MBE" -> remove any team names that match these exactly
        - Be case-insensitive when matching names for removal
        
        Return ONLY the updated JSON data structure with NO additional text.
        """
        
        messages = [
            SystemMessage(content="You are a precise data processor that applies user feedback to JSON structures. Return only valid JSON with no wrapper text or explanations."),
            HumanMessage(content=prompt)
        ]
        
        # Get LLM response
        response = llm.invoke(messages)
        
        try:
            # Clean and parse response
            cleaned_content = clean_json_response(response.content)
            print(f"[FEEDBACK_PROCESSOR] LLM response (first 200 chars): {cleaned_content[:200]}...")
            
            updated_data = json.loads(cleaned_content)
            
            # Validate structure preserved
            if isinstance(updated_data, dict) and len(updated_data) > 0:
                # Log changes for debugging
                print(f"[FEEDBACK_PROCESSOR] After changes - Keys: {list(updated_data.keys())}")
                
                if data_type == "extracted_details":
                    # Log specific field changes
                    if "vendors" in updated_data and "vendors" in result_data:
                        orig_vendors = set(result_data.get("vendors", []))
                        new_vendors = set(updated_data.get("vendors", []))
                        removed = orig_vendors - new_vendors
                        added = new_vendors - orig_vendors
                        
                        if removed:
                            print(f"[FEEDBACK_PROCESSOR] Vendors removed: {removed}")
                        if added:
                            print(f"[FEEDBACK_PROCESSOR] Vendors added: {added}")
                        print(f"[FEEDBACK_PROCESSOR] Final vendors: {updated_data['vendors']}")
                    
                    if "application_teams" in updated_data and "application_teams" in result_data:
                        orig_teams = set(result_data.get("application_teams", []))
                        new_teams = set(updated_data.get("application_teams", []))
                        removed = orig_teams - new_teams
                        added = new_teams - orig_teams
                        
                        if removed:
                            print(f"[FEEDBACK_PROCESSOR] Teams removed: {removed}")
                        if added:
                            print(f"[FEEDBACK_PROCESSOR] Teams added: {added}")
                        print(f"[FEEDBACK_PROCESSOR] Final teams count: {len(updated_data['application_teams'])}")
                
                # Additional validation for specific removal requests
                feedback_lower = feedback.lower()
                if "remove" in feedback_lower:
                    # Verify Kaiser Permanente removal
                    if "kaiser" in feedback_lower and "permanente" in feedback_lower:
                        if "vendors" in updated_data:
                            still_has_kaiser = any("kaiser" in vendor.lower() and "permanente" in vendor.lower() 
                                                 for vendor in updated_data["vendors"])
                            if still_has_kaiser:
                                print(f"[FEEDBACK_PROCESSOR] WARNING: Kaiser Permanente still present, force removing")
                                updated_data["vendors"] = [v for v in updated_data["vendors"] 
                                                         if not ("kaiser" in v.lower() and "permanente" in v.lower())]
                    
                    # Verify specific team removals
                    teams_to_remove = ["base", "cdw", "env", "pkcc", "mbe"]
                    for team in teams_to_remove:
                        if team in feedback_lower and "application_teams" in updated_data:
                            # Case-insensitive removal
                            updated_data["application_teams"] = [t for t in updated_data["application_teams"] 
                                                               if team.lower() != t.lower()]
                
                logger.info(f"Successfully incorporated user feedback for {data_type}")
                return updated_data
            else:
                logger.warning("Updated data structure invalid, returning original")
                return result_data
                
        except json.JSONDecodeError as e:
            logger.warning(f"Failed to parse updated data JSON: {e}")
            logger.debug(f"Raw response: {response.content[:500]}...")
            return result_data
        
    except Exception as e:
        logger.error(f"Error incorporating feedback: {e}")
        return current_data
    

def incorporate_user_feedback(current_data: Dict[str, Any], feedback: str, status: str = None) -> Dict[str, Any]:
    """
    Incorporate arbitrary user feedback into ROM data structure
    Uses workflow status to determine data type instead of structure detection
    """
    if not llm:
        logger.error("LLM not initialized, returning original data")
        return current_data
        
    try:
        # Deep copy to avoid modifying input
        import copy
        result_data = copy.deepcopy(current_data)
        
        # Log feedback for debugging
        print(f"[FEEDBACK_PROCESSOR] Processing feedback: '{feedback}'")
        print(f"[FEEDBACK_PROCESSOR] Workflow status: {status}")
        
        # Determine data structure type from workflow status
        data_type = "unknown"
        if status in ["details_extracted", "user_review_pending"]:
            data_type = "extracted_details"
            print(f"[FEEDBACK_PROCESSOR] Data type: extracted_details (from status)")
            print(f"[FEEDBACK_PROCESSOR] Before changes - Keys: {list(result_data.keys())}")
            if "vendors" in result_data:
                print(f"[FEEDBACK_PROCESSOR] Before - Vendors: {result_data['vendors']}")
            if "application_teams" in result_data:
                print(f"[FEEDBACK_PROCESSOR] Before - Teams count: {len(result_data['application_teams'])}")
                
        elif status in ["detailed_rom_generated", "detailed_rom_review_pending"]:
            data_type = "detailed_rom"
            print(f"[FEEDBACK_PROCESSOR] Data type: detailed_rom (from status)")
            print(f"[FEEDBACK_PROCESSOR] Before changes - Items count: {len(result_data.get('items', []))}")
            print(f"[FEEDBACK_PROCESSOR] Before - Total cost: {result_data.get('total_cost', 'N/A')}")
            
        else:
            print(f"[FEEDBACK_PROCESSOR] WARNING: Unknown status '{status}', falling back to structure detection")
            # Fallback to old detection method
            if "overview" in result_data and "scope" in result_data:
                data_type = "extracted_details"
            elif "items" in result_data:
                data_type = "detailed_rom"

        # Create flexible prompts based on data type
        if data_type == "extracted_details":
            prompt = f"""
            Update this project details structure based on user feedback. Be flexible and interpret requests broadly.
            
            CURRENT EXTRACTED DETAILS:
            {json.dumps(result_data, indent=2)}

            USER FEEDBACK: {feedback}

            FLEXIBLE INTERPRETATION GUIDELINES:
            - Vendor changes: Add/remove from "vendors" array, be flexible with naming (partial matches OK)
            - Team changes: Add/remove from "application_teams" or "it_teams" arrays, handle abbreviations/nicknames
            - Text modifications: Update "overview", descriptions, or narrative fields as requested
            - Scope changes: Modify "scope.in_scope" or "scope.out_of_scope" arrays
            - Assumption updates: Modify "assumptions" array
            - Any other field: Update as requested by user
            
            REMOVAL GUIDELINES:
            - For "Remove X": Look for X in team names, vendor names, or any relevant fields
            - Be case-insensitive and allow partial matches (e.g., "NEDI" matches "NEDI Team")
            - Remove all instances across relevant fields
            
            IMPORTANT: Keep the exact same JSON structure and field names. Only change VALUES, not keys.
            Return ONLY the updated JSON structure with no additional text, explanations, or formatting.
            """
            
        elif data_type == "detailed_rom":
            prompt = f"""
            Update this detailed ROM structure based on user feedback. Handle any type of request flexibly.
            
            CURRENT ROM STRUCTURE:
            {json.dumps(result_data, indent=2)}

            USER FEEDBACK: {feedback}

            FLEXIBLE INTERPRETATION GUIDELINES:
            - Team/vendor removals: Remove entire items from "items" array, match by partial name/ID
            - Cost changes: Update "high_level_rom_k" values, handle any format user specifies
            - Formatting requests: Apply to cost fields (e.g., 2 decimal places, K/M notation)
            - Team/vendor additions: Add new items with reasonable costs and assumptions
            - Assumption updates: Modify "estimating_assumptions" text for relevant items
            - Item modifications: Update any field as requested (team names, descriptions, etc.)
            
            COST FORMATTING:
            - Always recalculate "total_cost" to match sum of all item costs
            - For formatting requests (2 decimal places, M/K notation), apply consistently
            - Examples: $1,500K becomes $1.50M if user wants M notation
            
            REMOVAL LOGIC:
            - For "Remove X" or "No X": Remove items where application_team contains X (case-insensitive)
            - Handle abbreviations (e.g., "NEDI" matches "NEDI Team", "NEDI Services", etc.)
            - After removals, renumber "s_no" sequentially (1, 2, 3...)
            
            Return ONLY the updated JSON structure with no additional text, explanations, or formatting.
            """
            
        elif data_type == "summary_rom" or ("name" in result_data and "executive_summary" in result_data):
            prompt = f"""
            Update this summary ROM structure based on user feedback. Handle text editing and formatting requests.
            
            CURRENT SUMMARY ROM:
            {json.dumps(result_data, indent=2)}

            USER FEEDBACK: {feedback}

            FLEXIBLE INTERPRETATION GUIDELINES:
            - Text modifications: Update "executive_summary" content as requested (make concise, elaborate, change tone, etc.)
            - Formatting requests: Apply to "rom_confidence_level" or other cost fields (2 decimal places, K/M notation)
            - Name changes: Update "name" field if requested
            - Content updates: Modify summary content, add/remove details, change focus areas
            
            TEXT EDITING EXAMPLES:
            - "Make more concise" -> Shorten executive_summary while keeping key points
            - "Add more detail" -> Expand executive_summary with relevant information
            - "Focus on risks" -> Emphasize risk factors in the summary
            - "Change tone to formal" -> Adjust language style
            
            FORMATTING EXAMPLES:
            - "2 decimal places" -> Convert "$1500K" to "$1.50M" or format as requested
            - "Use M for millions" -> Convert large K values to M notation
            
            Return ONLY the updated JSON structure with no additional text, explanations, or formatting.
            """
            
        else:
            # Generic prompt as fallback
            prompt = f"""
            Update the data structure based on user feedback. Be flexible and interpret requests broadly.
            
            CURRENT DATA:
            {json.dumps(result_data, indent=2)}

            USER FEEDBACK: {feedback}

            Apply the requested changes flexibly:
            - For removals: Remove matching items from arrays or fields
            - For additions: Add new items with reasonable defaults
            - For modifications: Update existing values as requested
            - For formatting: Apply to relevant fields (costs, numbers, text)
            
            Return ONLY the updated JSON structure with no additional text.
            """
        
        messages = [
            SystemMessage(content=f"You are a precise data processor for {data_type}. Return only valid JSON with no wrapper text."),
            HumanMessage(content=prompt)
        ]
        
        # Get LLM response
        response = llm.invoke(messages)
        
        try:
            # Clean and parse response
            cleaned_content = clean_json_response(response.content)
            print(f"[FEEDBACK_PROCESSOR] LLM response (first 200 chars): {cleaned_content[:200]}...")
            
            updated_data = json.loads(cleaned_content)
            
            # Validate and post-process based on data type
            if data_type == "detailed_rom":
                updated_data = _validate_and_fix_rom_structure(updated_data)
                
                print(f"[FEEDBACK_PROCESSOR] After changes - Items count: {len(updated_data.get('items', []))}")
                print(f"[FEEDBACK_PROCESSOR] After changes - Total cost: {updated_data.get('total_cost', 'N/A')}")
                
            elif data_type == "extracted_details":
                # Log changes for debugging
                if "vendors" in updated_data and "vendors" in result_data:
                    orig_vendors = set(result_data.get("vendors", []))
                    new_vendors = set(updated_data.get("vendors", []))
                    removed = orig_vendors - new_vendors
                    added = new_vendors - orig_vendors
                    
                    if removed:
                        print(f"[FEEDBACK_PROCESSOR] Vendors removed: {removed}")
                    if added:
                        print(f"[FEEDBACK_PROCESSOR] Vendors added: {added}")
                
                if "application_teams" in updated_data and "application_teams" in result_data:
                    orig_teams = set(result_data.get("application_teams", []))
                    new_teams = set(updated_data.get("application_teams", []))
                    removed = orig_teams - new_teams
                    added = new_teams - orig_teams
                    
                    if removed:
                        print(f"[FEEDBACK_PROCESSOR] Teams removed: {removed}")
                    if added:
                        print(f"[FEEDBACK_PROCESSOR] Teams added: {added}")
            
            logger.info(f"Successfully incorporated user feedback for {data_type} (status: {status})")
            return updated_data
                
        except json.JSONDecodeError as e:
            logger.warning(f"Failed to parse updated data JSON: {e}")
            logger.debug(f"Raw response: {response.content[:500]}...")
            return result_data
        
    except Exception as e:
        logger.error(f"Error incorporating feedback: {e}")
        return current_data


def _validate_and_fix_rom_structure(rom_data: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and fix ROM structure after feedback processing"""
    if not isinstance(rom_data, dict):
        return {"items": [], "total_cost": "TBD"}
    
    # Ensure items exist and are valid
    items = rom_data.get("items", [])
    if not isinstance(items, list):
        items = []
    
    # Fix item structure and calculate total
    fixed_items = []
    total_cost = 0
    
    for i, item in enumerate(items, 1):
        if isinstance(item, dict):
            # Fix s_no
            item["s_no"] = str(i)
            
            # Ensure required fields exist
            if "application_team" not in item:
                item["application_team"] = f"Team {i}"
            if "high_level_rom_k" not in item:
                item["high_level_rom_k"] = "$0k"
            if "estimating_assumptions" not in item:
                item["estimating_assumptions"] = "No assumptions provided"
            
            # Extract and sum cost
            cost_value = _extract_cost_value(item.get("high_level_rom_k", "0"))
            total_cost += cost_value
            
            fixed_items.append(item)
    
    rom_data["items"] = fixed_items
    
    # Set total cost
    if total_cost > 0:
        rom_data["total_cost"] = f"${total_cost}k"
    else:
        rom_data["total_cost"] = "TBD"
    
    return rom_data


def _extract_cost_value(cost_str: str) -> float:
    """Extract numeric value from cost string like '$150k'"""
    if not cost_str:
        return 0.0
    
    import re
    cost_str = str(cost_str).upper()
    
    # Extract number
    match = re.search(r'[\d,]+\.?\d*', cost_str.replace(',', ''))
    if not match:
        return 0.0
    
    number = float(match.group())
    
    # Handle multipliers
    if 'M' in cost_str:
        return number * 1000  # Convert millions to thousands
    elif 'K' in cost_str:
        return number
    else:
        return number  # Assume it's already in thousands


def create_comprehensive_modifications(modifications: Dict[str, Any], current_state: Any) -> Dict[str, Any]:
    """
    Create comprehensive modifications by directly processing user requests
    This is a simpler, more direct approach that bypasses complex interpretation
    """
    if not llm:
        logger.error("LLM not initialized for comprehensive modifications")
        return {"error": "LLM not available"}
    
    try:
        print(f"[COMPREHENSIVE_MOD] Processing modifications: {modifications}")
        
        # Convert current state components to dictionaries for processing
        modifications_to_apply = {}
        
        # Process each user request
        for field, request in modifications.items():
            if not request or request.strip() == "":
                continue
                
            print(f"[COMPREHENSIVE_MOD] Processing field '{field}': {request}")
            
            # Determine what components this affects
            if field.lower() in ['vendors', 'teams', 'scope', 'assumptions']:
                modifications_to_apply['extracted_details'] = modifications_to_apply.get('extracted_details', [])
                modifications_to_apply['extracted_details'].append(f"{field}: {request}")
                
            if field.lower() in ['detailed_rom', 'costs', 'estimates', 'teams']:
                modifications_to_apply['detailed_rom'] = modifications_to_apply.get('detailed_rom', [])
                modifications_to_apply['detailed_rom'].append(f"{field}: {request}")
                
            if field.lower() in ['executive_summary', 'summary', 'general', 'total_cost']:
                modifications_to_apply['summary_rom'] = modifications_to_apply.get('summary_rom', [])
                modifications_to_apply['summary_rom'].append(f"{field}: {request}")
        
        # Return a simple structure for direct application
        return {
            "modifications_to_apply": modifications_to_apply,
            "user_request": modifications,
            "success": True
        }
        
    except Exception as e:
        logger.error(f"Error creating comprehensive modifications: {e}")
        return {"error": str(e)}


def interpret_modification_request(modifications: Dict[str, Any], current_state: Any) -> Dict[str, Any]:
    """
    Interpret user modification requests and create a structured interpretation
    
    This function analyzes the user's modification request and determines:
    1. What components need to be modified (extracted details, detailed ROM, summary)
    2. What type of changes are requested (local vs global)
    3. What specific changes need to be applied
    
    Args:
        modifications: User's modification request as dictionary
        current_state: Current workflow state
        
    Returns:
        Dictionary with interpretation of changes needed
    """
    if not llm:
        logger.error("LLM not initialized for modification interpretation")
        return {"error": "LLM not available"}
    
    try:
        print(f"[INTERPRET_MOD] Analyzing modifications: {modifications}")
        
        # Analyze current state components
        has_extracted_details = hasattr(current_state, 'extracted_details') and current_state.extracted_details
        has_detailed_rom = hasattr(current_state, 'detailed_rom') and current_state.detailed_rom
        has_summary = hasattr(current_state, 'summary_rom') and current_state.summary_rom
        
        print(f"[INTERPRET_MOD] State components: details={has_extracted_details}, rom={has_detailed_rom}, summary={has_summary}")
        
        # Create context for LLM - convert Pydantic models to dicts for JSON serialization
        state_context = {
            "has_extracted_details": has_extracted_details,
            "has_detailed_rom": has_detailed_rom,
            "has_summary": has_summary,
            "current_status": str(current_state.status)
        }
        
        if has_extracted_details:
            # Safely extract data from extracted_details (could be Pydantic model or dict)
            if hasattr(current_state.extracted_details, 'dict'):
                details_dict = current_state.extracted_details.dict()
            else:
                details_dict = current_state.extracted_details
                
            state_context["extracted_details_summary"] = {
                "overview": details_dict.get("overview", "")[:200] if details_dict.get("overview") else "",
                "teams_count": len(details_dict.get("application_teams", [])),
                "vendors_count": len(details_dict.get("vendors", [])),
                "sample_teams": details_dict.get("application_teams", [])[:3],  # First 3 teams for context
                "sample_vendors": details_dict.get("vendors", [])[:3]  # First 3 vendors for context
            }
        
        if has_detailed_rom:
            # Safely extract data from detailed_rom (could be Pydantic model or dict)
            if hasattr(current_state.detailed_rom, 'dict'):
                rom_dict = current_state.detailed_rom.dict()
            else:
                rom_dict = current_state.detailed_rom
                
            state_context["detailed_rom_summary"] = {
                "items_count": len(rom_dict.get("items", [])),
                "total_cost": rom_dict.get("total_cost", "Unknown"),
                "sample_teams": [item.get("application_team", "") for item in rom_dict.get("items", [])[:3]]  # First 3 teams
            }
            
        if has_summary:
            # Safely extract data from summary_rom
            if hasattr(current_state.summary_rom, 'dict'):
                summary_dict = current_state.summary_rom.dict()
            else:
                summary_dict = current_state.summary_rom
                
            state_context["summary_rom_summary"] = {
                "name": summary_dict.get("name", "")[:50],
                "confidence_level": summary_dict.get("rom_confidence_level", ""),
                "has_executive_summary": bool(summary_dict.get("executive_summary"))
            }
        
        prompt = f"""
        You are an expert business analyst interpreting user modification requests for ROM estimates.
        
        CURRENT ROM STATE:
        {json.dumps(state_context, indent=2)}
        
        USER MODIFICATION REQUEST:
        {json.dumps(modifications, indent=2)}
        
        INSTRUCTIONS:
        Interpret the user's modification request flexibly and broadly. Users can request ANY type of change:
        - Text modifications (make summary more concise, change wording, etc.)
        - Data changes (remove vendors/teams, add items, modify costs)
        - Formatting requests (change number formats, currency display)
        - Structural changes (reorganize, combine items, split items)
        - Content updates (assumptions, risks, scope changes)
        
        The user's request can be vague, specific, or mixed. Extract the intent and determine what needs to change.
        
        ANALYSIS REQUIRED:
        1. What is the user trying to accomplish? (broad interpretation)
        2. Which ROM components need updating? (extracted_details, detailed_rom, summary_rom)
        3. What specific changes should be applied?
        4. What order should changes be applied in?
        
        FLEXIBILITY GUIDELINES:
        - If user mentions "vendors" - look at extracted_details and detailed_rom for vendor-related items
        - If user mentions "teams" - look at both application_teams and detailed_rom items  
        - If user mentions "costs" or "estimates" - focus on detailed_rom items and totals
        - If user mentions "summary" or "executive" - focus on summary_rom
        - If user mentions formatting (2 decimal places, K/M notation) - apply to relevant cost fields
        - For removals - remove from ALL relevant components (cascading effect)
        - For additions - add to appropriate components with reasonable defaults
        
        Return your analysis in this JSON format:
        {{
            "interpretation": {{
                "user_intent": "What the user is trying to accomplish",
                "scope": "local|global|mixed",
                "change_types": ["list of change types: removal, addition, modification, formatting, text_edit"],
                "confidence": "high|medium|low"
            }},
            "components_affected": {{
                "extracted_details": {{
                    "needs_update": true|false,
                    "changes": ["specific natural language changes to apply"]
                }},
                "detailed_rom": {{
                    "needs_update": true|false,
                    "changes": ["specific natural language changes to apply"]
                }},
                "summary_rom": {{
                    "needs_update": true|false,
                    "changes": ["specific natural language changes to apply"]
                }}
            }},
            "change_sequence": [
                "Step 1: what to do first",
                "Step 2: what to do second", 
                "Step 3: final steps"
            ]
        }}
        
        Be flexible and comprehensive. Capture the user's intent even if their request is informal or incomplete.
        """
        
        messages = [
            SystemMessage(content="You are an expert business analyst that interprets ROM modification requests. Return only valid JSON."),
            HumanMessage(content=prompt)
        ]
        
        response = llm.invoke(messages)
        
        try:
            cleaned_content = clean_json_response(response.content)
            interpretation = json.loads(cleaned_content)
            
            print(f"[INTERPRET_MOD] Interpretation successful: {interpretation.get('interpretation', {}).get('scope', 'unknown')} scope")
            return interpretation
            
        except json.JSONDecodeError as e:
            logger.warning(f"Failed to parse interpretation JSON: {e}")
            return {"error": f"JSON parsing failed: {str(e)}"}
            
    except Exception as e:
        logger.error(f"Error interpreting modification request: {e}")
        return {"error": str(e)}


def apply_comprehensive_modifications(current_state: Any, comprehensive_mods: Dict[str, Any]) -> Any:
    """
    Apply comprehensive modifications directly to state components
    Simpler approach that handles user requests more directly
    """
    if "error" in comprehensive_mods:
        logger.error(f"Cannot apply modifications due to error: {comprehensive_mods['error']}")
        return current_state
    
    try:
        import copy
        modified_state = copy.deepcopy(current_state)
        
        print(f"[APPLY_COMPREHENSIVE] Applying comprehensive modifications")
        
        modifications_to_apply = comprehensive_mods.get("modifications_to_apply", {})
        user_request = comprehensive_mods.get("user_request", {})
        
        # Apply to extracted details
        if "extracted_details" in modifications_to_apply and hasattr(modified_state, 'extracted_details') and modified_state.extracted_details:
            print(f"[APPLY_COMPREHENSIVE] Updating extracted details")
            
            for mod_request in modifications_to_apply["extracted_details"]:
                # Convert to dict for processing
                if hasattr(modified_state.extracted_details, 'dict'):
                    details_dict = modified_state.extracted_details.dict()
                else:
                    details_dict = modified_state.extracted_details
                
                # Apply modification
                details_dict = incorporate_user_feedback(details_dict, mod_request, "details_extracted")
                
                # Convert back to object
                if hasattr(modified_state.extracted_details, 'dict'):
                    from .schema import ExtractedDetails
                    modified_state.extracted_details = ExtractedDetails(**details_dict)
                else:
                    modified_state.extracted_details = details_dict
        
        # Apply to detailed ROM
        if "detailed_rom" in modifications_to_apply and hasattr(modified_state, 'detailed_rom') and modified_state.detailed_rom:
            print(f"[APPLY_COMPREHENSIVE] Updating detailed ROM")
            
            for mod_request in modifications_to_apply["detailed_rom"]:
                # Convert to dict for processing
                if hasattr(modified_state.detailed_rom, 'dict'):
                    rom_dict = modified_state.detailed_rom.dict()
                else:
                    rom_dict = modified_state.detailed_rom
                
                # Apply modification
                rom_dict = incorporate_user_feedback(rom_dict, mod_request, "detailed_rom_generated")
                
                # Convert back to object
                if hasattr(modified_state.detailed_rom, 'dict'):
                    from .schema import DetailedROM
                    modified_state.detailed_rom = DetailedROM(**rom_dict)
                else:
                    modified_state.detailed_rom = rom_dict
        
        # Apply to summary ROM
        if "summary_rom" in modifications_to_apply and hasattr(modified_state, 'summary_rom') and modified_state.summary_rom:
            print(f"[APPLY_COMPREHENSIVE] Updating summary ROM")
            
            for mod_request in modifications_to_apply["summary_rom"]:
                # Convert to dict for processing
                if hasattr(modified_state.summary_rom, 'dict'):
                    summary_dict = modified_state.summary_rom.dict()
                else:
                    summary_dict = modified_state.summary_rom
                
                # Apply modification - use generic type since summary could be different
                summary_dict = incorporate_user_feedback(summary_dict, mod_request, "summary_rom")
                
                # Convert back to object
                if hasattr(modified_state.summary_rom, 'dict'):
                    from .schema import SummaryROM
                    modified_state.summary_rom = SummaryROM(**summary_dict)
                else:
                    modified_state.summary_rom = summary_dict
        
        # Update metadata
        from datetime import datetime
        modified_state.updated_at = datetime.now()
        
        print(f"[APPLY_COMPREHENSIVE] Comprehensive modifications applied successfully")
        return modified_state
        
    except Exception as e:
        logger.error(f"Error applying comprehensive modifications: {e}")
        print(f"[APPLY_COMPREHENSIVE] Error: {e}")
        import traceback
        traceback.print_exc()
        return current_state


def apply_modifications_to_state(current_state: Any, interpretation: Dict[str, Any]) -> Any:
    """
    Apply modifications to workflow state based on interpretation
    
    This function applies the changes identified in the interpretation to the
    appropriate components of the workflow state, handling dependencies and
    ensuring consistency across all components.
    
    Args:
        current_state: Current workflow state
        interpretation: Modification interpretation from interpret_modification_request
        
    Returns:
        Modified workflow state
    """
    if "error" in interpretation:
        logger.error(f"Cannot apply modifications due to interpretation error: {interpretation['error']}")
        return current_state
    
    try:
        # Deep copy state to avoid modifying original
        import copy
        modified_state = copy.deepcopy(current_state)
        
        print(f"[APPLY_MOD] Applying modifications based on interpretation")
        
        components_affected = interpretation.get("components_affected", {})
        change_sequence = interpretation.get("change_sequence", [])
        
        print(f"[APPLY_MOD] Change sequence: {change_sequence}")
        
        # Apply changes in sequence
        for step in change_sequence:
            print(f"[APPLY_MOD] Executing step: {step}")
            
            if "extracted_details" in step.lower() and components_affected.get("extracted_details", {}).get("needs_update"):
                # Apply changes to extracted details
                if hasattr(modified_state, 'extracted_details') and modified_state.extracted_details:
                    changes = components_affected["extracted_details"].get("changes", [])
                    modified_state.extracted_details = _apply_changes_to_extracted_details(
                        modified_state.extracted_details, changes
                    )
                    print(f"[APPLY_MOD] Updated extracted details")
            
            elif "detailed_rom" in step.lower() and components_affected.get("detailed_rom", {}).get("needs_update"):
                # Apply changes to detailed ROM
                if hasattr(modified_state, 'detailed_rom') and modified_state.detailed_rom:
                    changes = components_affected["detailed_rom"].get("changes", [])
                    modified_state.detailed_rom = _apply_changes_to_detailed_rom(
                        modified_state.detailed_rom, changes
                    )
                    print(f"[APPLY_MOD] Updated detailed ROM")
            
            elif "summary" in step.lower() and components_affected.get("summary_rom", {}).get("needs_update"):
                # Apply changes to summary ROM
                if hasattr(modified_state, 'summary_rom') and modified_state.summary_rom:
                    changes = components_affected["summary_rom"].get("changes", [])
                    modified_state.summary_rom = _apply_changes_to_summary_rom(
                        modified_state.summary_rom, changes
                    )
                    print(f"[APPLY_MOD] Updated summary ROM")
            
            elif "recalculate" in step.lower():
                # Recalculate totals and dependencies
                if hasattr(modified_state, 'detailed_rom') and modified_state.detailed_rom:
                    modified_state.detailed_rom = _recalculate_rom_totals(modified_state.detailed_rom)
                    print(f"[APPLY_MOD] Recalculated ROM totals")
        
        # Update metadata
        from datetime import datetime
        modified_state.updated_at = datetime.now()
        
        print(f"[APPLY_MOD] Modifications applied successfully")
        return modified_state
        
    except Exception as e:
        logger.error(f"Error applying modifications to state: {e}")
        return current_state


def _apply_changes_to_extracted_details(extracted_details, changes: List[str]):
    """Apply specific changes to extracted details component"""
    try:
        # Convert to dict for easier manipulation
        details_dict = extracted_details.dict() if hasattr(extracted_details, 'dict') else extracted_details
        
        for change in changes:
            print(f"[APPLY_DETAILS] Applying change: {change}")
            
            # Use the existing incorporate_user_feedback function
            details_dict = incorporate_user_feedback(details_dict, change, "details_extracted")
        
        # Convert back to object if needed
        if hasattr(extracted_details, 'dict'):
            from .schema import ExtractedDetails
            return ExtractedDetails(**details_dict)
        else:
            return details_dict
            
    except Exception as e:
        logger.error(f"Error applying changes to extracted details: {e}")
        return extracted_details


def _apply_changes_to_detailed_rom(detailed_rom, changes: List[str]):
    """Apply specific changes to detailed ROM component"""
    try:
        # Convert to dict for easier manipulation
        rom_dict = detailed_rom.dict() if hasattr(detailed_rom, 'dict') else detailed_rom
        
        for change in changes:
            print(f"[APPLY_ROM] Applying change: {change}")
            
            # Use the existing incorporate_user_feedback function
            rom_dict = incorporate_user_feedback(rom_dict, change, "detailed_rom_generated")
        
        # Convert back to object if needed
        if hasattr(detailed_rom, 'dict'):
            from .schema import DetailedROM
            return DetailedROM(**rom_dict)
        else:
            return rom_dict
            
    except Exception as e:
        logger.error(f"Error applying changes to detailed ROM: {e}")
        return detailed_rom


def _apply_changes_to_summary_rom(summary_rom, changes: List[str]):
    """Apply specific changes to summary ROM component"""
    try:
        # Convert to dict for easier manipulation
        summary_dict = summary_rom.dict() if hasattr(summary_rom, 'dict') else summary_rom
        
        for change in changes:
            print(f"[APPLY_SUMMARY] Applying change: {change}")
            
            # Use LLM to apply text changes to summary
            if "executive_summary" in summary_dict:
                summary_dict["executive_summary"] = _modify_text_with_llm(
                    summary_dict["executive_summary"], change
                )
            
            # Handle other summary modifications
            if "name" in change.lower() and "name" in summary_dict:
                summary_dict["name"] = _modify_text_with_llm(summary_dict["name"], change)
        
        # Convert back to object if needed
        if hasattr(summary_rom, 'dict'):
            from .schema import SummaryROM
            return SummaryROM(**summary_dict)
        else:
            return summary_dict
            
    except Exception as e:
        logger.error(f"Error applying changes to summary ROM: {e}")
        return summary_rom


def _modify_text_with_llm(original_text: str, modification_request: str) -> str:
    """Use LLM to modify text based on user request"""
    if not llm:
        return original_text
    
    try:
        prompt = f"""
        Modify the following text based on the user's request:
        
        ORIGINAL TEXT:
        {original_text}
        
        MODIFICATION REQUEST:
        {modification_request}
        
        Return ONLY the modified text with no additional formatting or explanations.
        """
        
        messages = [
            SystemMessage(content="You are a text editor that applies specific modification requests to text. Return only the modified text."),
            HumanMessage(content=prompt)
        ]
        
        response = llm.invoke(messages)
        return response.content.strip() if response and response.content else original_text
        
    except Exception as e:
        logger.error(f"Error modifying text with LLM: {e}")
        return original_text


def _recalculate_rom_totals(detailed_rom):
    """Recalculate ROM totals after item changes"""
    try:
        # Convert to dict for easier manipulation
        rom_dict = detailed_rom.dict() if hasattr(detailed_rom, 'dict') else detailed_rom
        
        # Recalculate total cost
        total_cost = 0
        items = rom_dict.get("items", [])
        
        for item in items:
            cost_value = _extract_cost_value(item.get("high_level_rom_k", "0"))
            total_cost += cost_value
        
        # Update total cost
        if total_cost > 0:
            rom_dict["total_cost"] = f"${total_cost}k"
        else:
            rom_dict["total_cost"] = "TBD"
        
        print(f"[RECALC_ROM] Recalculated total: {rom_dict['total_cost']}")
        
        # Convert back to object if needed
        if hasattr(detailed_rom, 'dict'):
            from .schema import DetailedROM
            return DetailedROM(**rom_dict)
        else:
            return rom_dict
            
    except Exception as e:
        logger.error(f"Error recalculating ROM totals: {e}")
        return detailed_rom


def generate_modification_summary(original_state: Any, modified_state: Any, modifications_info: Dict[str, Any]) -> str:
    """
    Generate a human-readable summary of what changes were applied
    
    Args:
        original_state: State before modifications
        modified_state: State after modifications
        modifications_info: Either interpretation dict or comprehensive_mods dict
        
    Returns:
        String summary of changes made
    """
    try:
        changes_made = []
        
        # Check if this is comprehensive mods or interpretation
        is_comprehensive = "modifications_to_apply" in modifications_info
        user_request = modifications_info.get("user_request", {}) if is_comprehensive else modifications_info
        
        # Check extracted details changes
        if (hasattr(original_state, 'extracted_details') and original_state.extracted_details and
            hasattr(modified_state, 'extracted_details') and modified_state.extracted_details):
            
            orig_details = original_state.extracted_details
            mod_details = modified_state.extracted_details
            
            # Check vendor changes
            if hasattr(orig_details, 'vendors') and hasattr(mod_details, 'vendors'):
                orig_vendors = set(orig_details.vendors or [])
                mod_vendors = set(mod_details.vendors or [])
                
                added_vendors = mod_vendors - orig_vendors
                removed_vendors = orig_vendors - mod_vendors
                
                if added_vendors:
                    changes_made.append(f"Added vendors: {', '.join(added_vendors)}")
                if removed_vendors:
                    changes_made.append(f"Removed vendors: {', '.join(removed_vendors)}")
            
            # Check team changes
            if hasattr(orig_details, 'application_teams') and hasattr(mod_details, 'application_teams'):
                orig_teams = set(orig_details.application_teams or [])
                mod_teams = set(mod_details.application_teams or [])
                
                added_teams = mod_teams - orig_teams
                removed_teams = orig_teams - mod_teams
                
                if added_teams:
                    changes_made.append(f"Added teams: {', '.join(added_teams)}")
                if removed_teams:
                    changes_made.append(f"Removed teams: {', '.join(removed_teams)}")
        
        # Check detailed ROM changes
        if (hasattr(original_state, 'detailed_rom') and original_state.detailed_rom and
            hasattr(modified_state, 'detailed_rom') and modified_state.detailed_rom):
            
            orig_rom = original_state.detailed_rom
            mod_rom = modified_state.detailed_rom
            
            # Check item count changes
            orig_items = len(orig_rom.items) if hasattr(orig_rom, 'items') and orig_rom.items else 0
            mod_items = len(mod_rom.items) if hasattr(mod_rom, 'items') and mod_rom.items else 0
            
            if orig_items != mod_items:
                changes_made.append(f"ROM items changed from {orig_items} to {mod_items}")
            
            # Check total cost changes
            orig_total = getattr(orig_rom, 'total_cost', 'Unknown')
            mod_total = getattr(mod_rom, 'total_cost', 'Unknown')
            
            if orig_total != mod_total:
                changes_made.append(f"Total cost updated from {orig_total} to {mod_total}")
        
        # Generate summary
        if changes_made:
            summary = "Successfully applied the following changes: " + "; ".join(changes_made)
        else:
            summary = "Modifications were processed but no significant changes detected"
        
        # Add user request info for context
        if user_request:
            request_items = [f"{k}: {v}" for k, v in user_request.items() if v and str(v).strip()]
            if request_items:
                summary += f" (User requested: {'; '.join(request_items)})"
        
        return summary
        
    except Exception as e:
        logger.error(f"Error generating modification summary: {e}")
        return f"Modifications applied successfully (summary generation failed: {str(e)})"

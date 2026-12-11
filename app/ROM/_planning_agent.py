"""
ROM Planning Agent - Intelligent Similar ROM Filtering
======================================================
Analyzes relevance of similar ROMs to current project context.
Uses LLM to identify which fields/aspects of reference ROMs are applicable.
"""

import json
import logging
from typing import Dict, Any, List, Optional

from app.ROM._llm import invoke_rom_llm

logger = logging.getLogger(__name__)


async def assess_rom_relevance(
    current_project: Dict[str, Any],
    candidate_rom: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Use LLM to assess which fields of a similar ROM are relevant to the current project.
    
    Args:
        current_project: Current project context with title, description, markets, etc.
        candidate_rom: Similar ROM from vector search result
    
    Returns:
        {
            'is_relevant': bool,
            'relevance_score': 0.0-1.0,
            'relevant_fields': {field: rationale, ...},
            'key_insights': str,
            'extraction_summary': str,
        }
    """
    
    # Build concise project summary for context
    project_snapshot = {
        'title': _truncate(current_project.get('title', ''), 100),
        'description': _truncate(current_project.get('description', ''), 300),
        'markets': current_project.get('markets', [])[:3],
        'business_domain': current_project.get('domain'),
        'confidence_level': current_project.get('confidence_level'),
        'has_files': bool(current_project.get('files_content')),
    }
    
    # Build condensed ROM snapshot to assess
    rom_snapshot = {
        'title': _truncate(candidate_rom.get('title', ''), 80),
        'markets': candidate_rom.get('markets', [])[:3],
        'deployment_model': candidate_rom.get('deployment_model'),
        'scope_in_count': len(candidate_rom.get('scope_in_scope', [])),
        'scope_out_count': len(candidate_rom.get('scope_out_of_scope', [])),
        'assumptions_count': len(candidate_rom.get('assumptions', [])),
        'risks_count': len(candidate_rom.get('issues_and_risks', [])),
        'teams': candidate_rom.get('application_teams', [])[:2],
        'vendors': candidate_rom.get('vendor_names', [])[:2],
        'score': candidate_rom.get('score', 0),
    }
    
    system_prompt = """You are an expert ROM (Resource Optimization Model) analyst.
Your role: assess which specific aspects of a reference ROM are relevant to a new project.

Return valid JSON only. Be concise. Focus on actionable relevance."""
    
    user_prompt = f"""CURRENT PROJECT:
{json.dumps(project_snapshot, indent=2)}

REFERENCE ROM FROM KNOWLEDGE BASE:
{json.dumps(rom_snapshot, indent=2)}

Analyze relevance. Return ONLY this JSON (no markdown, no code blocks):
{{
  "is_relevant": true/false,
  "relevance_score": 0.1-1.0,
  "reason": "1 sentence why this ROM is/isn't relevant",
  "relevant_aspects": {{
    "scope": "YES" or "NO" or "PARTIAL",
    "assumptions": "YES" or "NO" or "PARTIAL",
    "risks": "YES" or "NO" or "PARTIAL",
    "deployment": "YES" or "NO" or "PARTIAL",
    "teams": "YES" or "NO" or "PARTIAL"
  }},
  "key_insight": "1-2 sentences on how this ROM helps estimate"
}}"""
    
    try:
        result = invoke_rom_llm(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            task_type="assess_rom_relevance",
            expect_json=True,
            max_tokens=300,
        )
        
        if result.get('success') and result.get('json'):
            parsed = result['json']
            return {
                'is_relevant': parsed.get('is_relevant', True),
                'relevance_score': min(1.0, max(0.0, float(parsed.get('relevance_score', 0.5)))),
                'reason': parsed.get('reason', ''),
                'relevant_aspects': parsed.get('relevant_aspects', {}),
                'key_insight': parsed.get('key_insight', ''),
                'extraction_summary': 'Assessed by LLM',
            }
    except Exception as e:
        logger.warning(f"Error assessing ROM relevance: {e}")
    
    # Fallback: basic heuristic relevance
    market_match = _calculate_market_match(
        current_project.get('markets', []),
        candidate_rom.get('markets', [])
    )
    
    return {
        'is_relevant': market_match > 0,
        'relevance_score': market_match,
        'reason': 'Fallback heuristic assessment',
        'relevant_aspects': {
            'scope': 'PARTIAL',
            'assumptions': 'PARTIAL',
            'risks': 'YES',
        },
        'key_insight': f'Market overlap: {market_match:.1%}',
        'extraction_summary': 'Fallback (LLM call failed)',
    }


async def extract_relevant_rom_fields(
    rom_data: Dict[str, Any],
    relevance_assessment: Dict[str, Any],
    max_chars: int = 2000,
) -> Dict[str, Any]:
    """
    Extract only the relevant fields from a ROM based on assessment.
    
    Args:
        rom_data: Full ROM object from vector search
        relevance_assessment: Output from assess_rom_relevance()
        max_chars: Max chars for the extracted content
    
    Returns:
        {
            'rom_title': str,
            'key_aspects': {...extracted fields...},
            'char_count': int,
        }
    """
    
    aspects = relevance_assessment.get('relevant_aspects', {})
    extracted = {
        'rom_title': rom_data.get('title', 'Unknown ROM'),
        'relevance_score': relevance_assessment.get('relevance_score', 0),
    }
    
    char_budget = max_chars
    
    # Add scope if relevant
    if aspects.get('scope') != 'NO':
        scope_in = rom_data.get('scope_in_scope', [])[:3]
        scope_out = rom_data.get('scope_out_of_scope', [])[:2]
        if scope_in or scope_out:
            extracted['scope'] = {
                'in': scope_in,
                'out': scope_out,
            }
            char_budget -= 200
    
    # Add assumptions if relevant
    if aspects.get('assumptions') != 'NO' and char_budget > 400:
        assumptions = rom_data.get('assumptions', [])[:2]
        if assumptions:
            extracted['assumptions'] = assumptions
            char_budget -= 200
    
    # Add risks if relevant
    if aspects.get('risks') != 'NO' and char_budget > 300:
        risks = rom_data.get('issues_and_risks', [])[:2]
        if risks:
            extracted['risks'] = risks
            char_budget -= 200
    
    # Add key insight from assessment
    if char_budget > 0:
        extracted['insight'] = relevance_assessment.get('key_insight', '')
    
    content_str = json.dumps(extracted)
    
    return {
        'rom_title': extracted.get('rom_title'),
        'extracted_fields': extracted,
        'char_count': len(content_str),
        'truncated': len(content_str) > max_chars,
    }


def condense_roms_deduplication(
    extracted_roms_list: List[Dict[str, Any]],
    max_total_chars: int = 10000,
) -> Dict[str, Any]:
    """
    Combine multiple extracted ROMs, deduplicate common findings.
    
    Args:
        extracted_roms_list: List of outputs from extract_relevant_rom_fields()
        max_total_chars: Total char budget for all ROMs combined
    
    Returns:
        {
            'condensed_roms': [...],
            'deduplicated_findings': {...},
            'total_chars': int,
            'rom_count': int,
        }
    """
    
    if not extracted_roms_list:
        return {
            'condensed_roms': [],
            'deduplicated_findings': {},
            'total_chars': 0,
            'rom_count': 0,
        }
    
    # Sort by relevance score (highest first)
    sorted_roms = sorted(
        extracted_roms_list,
        key=lambda x: x.get('extracted_fields', {}).get('relevance_score', 0),
        reverse=True
    )
    
    condensed = []
    total_chars = 0
    seen_assumptions = set()
    seen_risks = set()
    
    for rom in sorted_roms:
        rom_chars = rom.get('char_count', 0)
        
        # Stop if adding this ROM exceeds budget
        if total_chars + rom_chars > max_total_chars:
            logger.info(f"ROM condensing: stopping at {len(condensed)}, char budget exhausted")
            break
        
        fields = rom.get('extracted_fields', {})
        
        # Deduplicate assumptions and risks
        assumptions = fields.get('assumptions', [])
        risks = fields.get('risks', [])
        
        # Filter out already-seen assumptions/risks
        unique_assumptions = [a for a in assumptions if a not in seen_assumptions]
        unique_risks = [r for r in risks if r not in seen_risks]
        
        # Update seen items
        seen_assumptions.update(assumptions)
        seen_risks.update(risks)
        
        # Update fields with deduplicated items
        if unique_assumptions:
            fields['assumptions'] = unique_assumptions
        if unique_risks:
            fields['risks'] = unique_risks
        
        condensed.append(fields)
        total_chars += rom_chars
    
    return {
        'condensed_roms': condensed,
        'deduplicated_findings': {
            'total_assumptions_seen': len(seen_assumptions),
            'total_risks_seen': len(seen_risks),
        },
        'total_chars': total_chars,
        'rom_count': len(condensed),
    }


def _truncate(text: str, max_len: int) -> str:
    """Truncate text to max length."""
    if not text:
        return ''
    if len(text) <= max_len:
        return text
    return text[:max_len].rsplit(' ', 1)[0] + '...'


def _calculate_market_match(current_markets: List[str], rom_markets: List[str]) -> float:
    """Calculate market overlap ratio."""
    if not current_markets or not rom_markets:
        return 0.0
    
    overlap = len(set(current_markets) & set(rom_markets))
    total = len(set(current_markets) | set(rom_markets))
    
    if total == 0:
        return 0.0
    return overlap / total

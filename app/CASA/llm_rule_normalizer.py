"""
llm_rule_normalizer.py
----------------------
Calls the KP Nexus LLM endpoint (via app.CASA._llm.invoke_llm) to parse
free-text rule cells from the WIP spreadsheet into a structured constraint
set that the data generator can act on reliably.

Each FieldRule comes in with raw_rules (list of "key: value" strings scraped
from the WIP).  The LLM returns a JSON object that fills in / refines:
  data_type, max_length, min_length, required, allowed_values,
  format_pattern, cross_field_rules, normalized_description
"""

import asyncio
import json
import logging
import re
from typing import List, Optional

from app.CASA.models import FieldRule
from app.CASA.domain_rules import normalize_field_domain
from app.CASA._llm import SystemMessage, HumanMessage, invoke_llm

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# System prompt — stable across all normalization calls
# ---------------------------------------------------------------------------
_SYSTEM_PROMPT = """You are a data governance expert specialising in healthcare
claims data and source-to-target mapping specifications.

Your job is to analyse raw field metadata scraped from a mapping spreadsheet
and return a precise, machine-readable JSON object describing the field's
validation constraints.

Return ONLY valid JSON — no markdown fences, no extra commentary.
Use null for absent/unknown values.  Use true/false (lowercase) for booleans.
"""

# ---------------------------------------------------------------------------
# User prompt template
# ---------------------------------------------------------------------------
_USER_PROMPT_TEMPLATE = """Analyse the following field metadata and extract structured validation rules.

Field name: {field_name}
Source column (manual input file): {source_column}
Raw metadata from mapping sheet:
{raw_rules_block}

Return a JSON object with exactly these keys:
{{
    "data_type": "string | integer | decimal | date | time | timestamp | boolean",
  "max_length": <integer or null>,
  "min_length": <integer or null>,
  "required": <true or false>,
  "allowed_values": <["val1","val2",...] or null>,
  "format_pattern": <"YYYY-MM-DD" or regex string or null>,
  "cross_field_rules": ["plain-English description of each cross-field rule"],
  "normalized_description": "One concise paragraph summarising ALL validation rules for this field."
}}

For date, time, and timestamp fields, put the required representation in
format_pattern. Never put a format mask such as YYYY/mm/dd or HH:mm:ss in
allowed_values.
Instructions such as Date, Time, or 3 digit integer are generated value domains,
not literal enum entries. Keep only actual literal choices such as None in
allowed_values for mixed domains. Preserve leading zeros for numeric identifiers.
"""


def _build_raw_rules_block(raw_rules: List[str]) -> str:
    return "\n".join(f"  - {r}" for r in raw_rules) if raw_rules else "  (no rules provided)"


def _parse_llm_json(text: str) -> Optional[dict]:
    """Strip any accidental markdown fences and parse JSON."""
    cleaned = re.sub(r"^```[a-z]*\n?", "", text.strip(), flags=re.MULTILINE)
    cleaned = re.sub(r"```$", "", cleaned.strip())
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as exc:
        logger.warning("LLM returned non-JSON: %s … (%s)", text[:200], exc)
        return None


def _apply_normalised(fr: FieldRule, data: dict) -> FieldRule:
    """Merge LLM-parsed data back into the FieldRule, preferring LLM values."""
    fr.data_type               = data.get("data_type") or fr.data_type
    fr.max_length              = data.get("max_length") or fr.max_length
    fr.min_length              = data.get("min_length") or fr.min_length
    fr.required                = data.get("required", fr.required)
    fr.allowed_values          = data.get("allowed_values") or fr.allowed_values
    fr.format_pattern          = data.get("format_pattern") or fr.format_pattern
    fr.cross_field_rules       = data.get("cross_field_rules") or []
    fr.normalized_description  = data.get("normalized_description") or ""
    return normalize_field_domain(fr)


async def _normalise_one(fr: FieldRule) -> FieldRule:
    """Call LLM for a single FieldRule and apply the result. Falls back to raw rules on any error."""
    user_prompt = _USER_PROMPT_TEMPLATE.format(
        field_name=fr.field_name,
        source_column=fr.source_column,
        raw_rules_block=_build_raw_rules_block(fr.raw_rules),
    )

    messages = [
        SystemMessage(_SYSTEM_PROMPT),
        HumanMessage(user_prompt),
    ]

    try:
        logger.info("🔄 Normalising: %s", fr.field_name)
        text = await invoke_llm(
            messages,
            model="gpt-4o-aisvc",
            temperature=0.0,
            max_tokens=1024,
            nuid="casa-testdata",
            teamName="CASA",
            assistantName="TestDataGen",
            event="rule_normalisation",
            sessionId="casa-rule-norm",
        )
        logger.info("   ✓ LLM responded: %d chars", len(text) if text else 0)
        
        data = _parse_llm_json(text)
        if data:
            fr = _apply_normalised(fr, data)
            logger.info("   ✓ Parsed: %s", fr.field_name)
        else:
            logger.warning("   ⚠️  Could not parse JSON for '%s'. Using raw rules.", fr.field_name)
            fr.normalized_description = " | ".join(fr.raw_rules) if fr.raw_rules else "No rules provided"
    except Exception as exc:
        logger.warning("   ❌ LLM failed for '%s': %s. Using raw rules.", fr.field_name, exc)
        fr.normalized_description = " | ".join(fr.raw_rules) if fr.raw_rules else "No rules provided"

    return fr


async def _normalise_one_with_semaphore(fr: FieldRule, semaphore: asyncio.Semaphore) -> FieldRule:
    """Wrapper around _normalise_one that uses semaphore to limit concurrency."""
    async with semaphore:
        return await _normalise_one(fr)


async def normalise_field_rules_async(field_rules: List[FieldRule]) -> List[FieldRule]:
    """Normalise all rules concurrently (one LLM call per field, limited to 4 concurrent). Awaitable."""
    logger.info("🚀 Starting LLM rule normalization for %d fields (max 4 concurrent)...", len(field_rules))
    
    # Create semaphore to limit to 4 concurrent LLM calls
    semaphore = asyncio.Semaphore(4)
    
    tasks = [_normalise_one_with_semaphore(fr, semaphore) for fr in field_rules]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    
    # Handle any task exceptions
    normalized = []
    for i, result in enumerate(results):
        if isinstance(result, Exception):
            logger.error("Task %d failed: %s", i, result)
        else:
            normalized.append(result)
    
    logger.info("✅ Normalization complete: %d/%d fields", len(normalized), len(field_rules))
    return normalized


def normalise_field_rules(field_rules: List[FieldRule]) -> List[FieldRule]:
    """
    Synchronous entry point for CLI usage.  Runs async LLM calls via asyncio.

    Parameters
    ----------
    field_rules  : list of FieldRule objects from rule_parser
    """
    if not field_rules:
        return field_rules

    logger.info("Normalising %d field rules via LLM …", len(field_rules))
    try:
        return asyncio.run(normalise_field_rules_async(field_rules))
    except RuntimeError:
        loop = asyncio.get_event_loop()
        return loop.run_until_complete(normalise_field_rules_async(field_rules))

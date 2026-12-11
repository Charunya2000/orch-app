"""
llm_data_generator.py
---------------------
For each normalised FieldRule the LLM generates a RuleCard:
  - happy_rows  : valid values covering typical, boundary, and variety cases
  - sad_rows    : invalid values — one per constraint violation

The LLM also writes a plain-English rationale for EVERY row so the tester
always knows WHY a value was chosen.

Cross-field rules are handled by passing related fields together in one prompt
so the LLM can produce coherent multi-field row combinations.
"""

import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from app.CASA.models import FieldRule, GeneratedRow, RuleCard
from app.CASA._llm import HumanMessage, SystemMessage, invoke_llm

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------
_SYSTEM_PROMPT = """You are a senior QA engineer and test data specialist for
healthcare claims processing systems.

You will be given the definition of ONE output field (name, data type,
constraints, validation rules) together with a few real example values for
context.

Your task: generate a complete set of test data rows that exercise every
validation rule — both valid (happy-path) and invalid (sad-path) values.

Rules for your response:
1. Return ONLY valid JSON — no markdown fences, no prose outside the JSON.
2. Generate at minimum:
   - 3 happy-path rows (typical value, boundary/edge, realistic variety)
   - 1 sad-path row per distinct constraint (max length, min length,
     required/null, invalid code, bad format, each cross-field rule)
3. Every row MUST include a "rationale" explaining which rule it tests.
4. Sad-path rows MUST also include "rule_violated" naming the broken rule.
5. Values must be realistic for healthcare claims data — not "abc" or "test".
"""

_USER_PROMPT_TEMPLATE = """Field definition:
  name            : {field_name}
  source column   : {source_column}
  data_type       : {data_type}
  max_length      : {max_length}
  min_length      : {min_length}
  required        : {required}
  allowed_values  : {allowed_values}
  format_pattern  : {format_pattern}
  cross_field_rules:
{cross_field_block}

Normalised rule summary:
  {normalized_description}

Example real values from existing data (for realism only — do NOT reproduce them verbatim):
  {example_values}

Return a JSON object with this exact shape:
{{
  "field_name": "{field_name}",
  "rule_description": "<one sentence summary of all constraints>",
  "happy_rows": [
    {{"value": "<value>", "rationale": "<why this is a valid test case>"}},
    ...
  ],
  "sad_rows": [
    {{"value": "<value>", "rule_violated": "<which rule>", "rationale": "<why this tests that violation>"}},
    ...
  ]
}}
"""

_CROSS_FIELD_SYSTEM_PROMPT = """You are a senior QA engineer for healthcare
claims processing systems.

You will be given a group of RELATED fields that share a cross-field validation
rule.  Generate complete row combinations (all fields at once) that exercise the
rule in both the passing and failing direction.

Return ONLY valid JSON — no markdown fences, no prose outside the JSON.
"""

_CROSS_FIELD_USER_TEMPLATE = """Cross-field rule: {rule_text}

Involved fields and their constraints:
{fields_block}

Return a JSON object:
{{
  "rule_description": "<plain-English description of the cross-field rule>",
  "happy_rows": [
    {{"values": {{"<field_name>": "<value>", ...}}, "rationale": "..."}},
    ...
  ],
  "sad_rows": [
    {{"values": {{"<field_name>": "<value>", ...}}, "rule_violated": "...", "rationale": "..."}},
    ...
  ]
}}
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_llm_json(text: str) -> Optional[dict]:
    cleaned = re.sub(r"^```[a-z]*\n?", "", text.strip(), flags=re.MULTILINE)
    cleaned = re.sub(r"```$", "", cleaned.strip())
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # Try to extract the first {...} block
        m = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if m:
            try:
                return json.loads(m.group())
            except json.JSONDecodeError:
                pass
        logger.warning("Could not parse LLM JSON: %s…", text[:300])
        return None


def _cross_field_block(fields: List[FieldRule]) -> str:
    lines = []
    for fr in fields:
        lines.append(
            f"  - {fr.field_name} (source: {fr.source_column})"
            f"  type={fr.data_type}"
            f"  max_len={fr.max_length}"
            f"  required={fr.required}"
            f"  allowed={fr.allowed_values}"
        )
    return "\n".join(lines)


def _fields_block(fields: List[FieldRule]) -> str:
    return _cross_field_block(fields)


# ---------------------------------------------------------------------------
# Per-field generation
# ---------------------------------------------------------------------------

async def _generate_one(fr: FieldRule) -> RuleCard:
    cross = "\n".join(f"    - {r}" for r in fr.cross_field_rules) or "    (none)"
    # Use example values if available, otherwise just indicate none
    examples = ", ".join(str(v) for v in fr.example_values[:5]) if fr.example_values else "(no real examples available — generate synthetic realistic values)"

    user_prompt = _USER_PROMPT_TEMPLATE.format(
        field_name=fr.field_name,
        source_column=fr.source_column,
        data_type=fr.data_type,
        max_length=fr.max_length if fr.max_length is not None else "not specified",
        min_length=fr.min_length if fr.min_length is not None else "not specified",
        required=fr.required,
        allowed_values=fr.allowed_values or "not specified",
        format_pattern=fr.format_pattern or "not specified",
        cross_field_block=cross,
        normalized_description=fr.normalized_description or "\n".join(fr.raw_rules) or "No rules provided",
        example_values=examples,
    )

    messages = [SystemMessage(_SYSTEM_PROMPT), HumanMessage(user_prompt)]

    try:
        text = await invoke_llm(
            messages,
            model="gpt-4o-aisvc",
            temperature=0.0,
            max_tokens=4096,
            nuid="casa-testdata",
            teamName="CASA",
            assistantName="TestDataGen",
            event="testdata_generation",
            sessionId="casa-datagen",
        )
        data = _parse_llm_json(text)
    except Exception as exc:
        logger.warning("LLM call failed for field '%s': %s", fr.field_name, exc)
        data = None

    if not data:
        # Fallback: minimal Rule Card so pipeline doesn't stall
        return RuleCard(
            field_name=fr.field_name,
            source_column=fr.source_column,
            rule_description=fr.normalized_description or "No description available",
            happy_rows=[{"value": None, "rationale": "LLM generation failed — placeholder"}],
            sad_rows=[],
        )

    return RuleCard(
        field_name=fr.field_name,
        source_column=fr.source_column,
        rule_description=data.get("rule_description", fr.normalized_description),
        happy_rows=data.get("happy_rows", []),
        sad_rows=data.get("sad_rows", []),
    )


# ---------------------------------------------------------------------------
# Cross-field combination generation
# ---------------------------------------------------------------------------

async def _generate_cross_field(
    rule_text: str,
    related_fields: List[FieldRule],
) -> Optional[dict]:
    """Returns a dict with happy_rows and sad_rows for a cross-field rule."""
    user_prompt = _CROSS_FIELD_USER_TEMPLATE.format(
        rule_text=rule_text,
        fields_block=_fields_block(related_fields),
    )
    messages = [SystemMessage(_CROSS_FIELD_SYSTEM_PROMPT), HumanMessage(user_prompt)]

    try:
        text = await invoke_llm(
            messages,
            model="gpt-4o-aisvc",
            temperature=0.0,
            max_tokens=2048,
            nuid="casa-testdata",
            teamName="CASA",
            assistantName="TestDataGen",
            event="cross_field_generation",
            sessionId="casa-crossfield",
        )
        return _parse_llm_json(text)
    except Exception as exc:
        logger.warning("Cross-field LLM call failed: %s", exc)
        return None


def _collect_cross_field_rules(
    field_rules: List[FieldRule],
) -> List[Tuple[str, List[FieldRule]]]:
    """
    Find all cross-field rules and group the affected FieldRules together.
    Returns list of (rule_text, [relevant FieldRule, ...]).
    A simple heuristic: if a rule mentions another field_name in the list,
    group those fields together.
    """
    field_names = {fr.field_name for fr in field_rules}
    seen_rules: Dict[str, List[FieldRule]] = {}

    for fr in field_rules:
        for rule in fr.cross_field_rules:
            rule_key = rule.strip().lower()
            if rule_key not in seen_rules:
                seen_rules[rule_key] = []
            seen_rules[rule_key].append(fr)
            # Also pull in any other field whose name appears in this rule text
            for other in field_rules:
                if other.field_name != fr.field_name and other.field_name.lower() in rule.lower():
                    if other not in seen_rules[rule_key]:
                        seen_rules[rule_key].append(other)

    return [(rule, fields) for rule, fields in seen_rules.items()]


# ---------------------------------------------------------------------------
# Main async orchestration
# ---------------------------------------------------------------------------

async def _generate_one_with_semaphore(fr: FieldRule, semaphore: asyncio.Semaphore) -> RuleCard:
    """Wrapper around _generate_one that uses semaphore to limit concurrency."""
    async with semaphore:
        return await _generate_one(fr)


async def _generate_cross_field_with_semaphore(
    rule_text: str, fields: List[FieldRule], semaphore: asyncio.Semaphore
) -> dict:
    """Wrapper around _generate_cross_field that uses semaphore to limit concurrency."""
    async with semaphore:
        return await _generate_cross_field(rule_text, fields)


async def generate_rule_cards_async(
    field_rules: List[FieldRule],
    include_cross_field: bool = True,
) -> Tuple[List[RuleCard], List[dict]]:
    """
    Awaitable entry point used by the FastAPI endpoint.

    Returns (rule_cards, cross_field_data).
    """
    # Per-field Rule Cards (concurrent, max 4 at a time)
    semaphore = asyncio.Semaphore(4)
    per_field_tasks = [_generate_one_with_semaphore(fr, semaphore) for fr in field_rules]
    logger.info("🎲 Generating test data for %d fields (max 4 concurrent)...", len(field_rules))
    rule_cards: List[RuleCard] = list(await asyncio.gather(*per_field_tasks))

    # Cross-field combinations
    cross_field_data: List[dict] = []
    if include_cross_field:
        groups = _collect_cross_field_rules(field_rules)
        if groups:
            logger.info("Generating cross-field scenarios for %d rule groups (max 4 concurrent)…", len(groups))
            cf_semaphore = asyncio.Semaphore(4)
            cf_tasks = [
                _generate_cross_field_with_semaphore(rule_text, fields, cf_semaphore)
                for rule_text, fields in groups
            ]
            cf_results = await asyncio.gather(*cf_tasks)
            for (rule_text, fields), result in zip(groups, cf_results):
                if result:
                    result["_rule_text"] = rule_text
                    result["_field_names"] = [f.field_name for f in fields]
                    result["_source_columns"] = [f.source_column for f in fields]
                    cross_field_data.append(result)

    return rule_cards, cross_field_data


def generate_rule_cards(
    field_rules: List[FieldRule],
    include_cross_field: bool = True,
) -> Tuple[List[RuleCard], List[dict]]:
    """
    Synchronous entry point for CLI usage.

    Parameters
    ----------
    field_rules         : normalised FieldRule list
    include_cross_field : also generate cross-field combination rows

    Returns
    -------
    (rule_cards, cross_field_data)
    """
    if not field_rules:
        return [], []

    logger.info("Generating test data for %d fields …", len(field_rules))
    try:
        return asyncio.run(generate_rule_cards_async(field_rules, include_cross_field))
    except RuntimeError:
        loop = asyncio.get_event_loop()
        return loop.run_until_complete(generate_rule_cards_async(field_rules, include_cross_field))


# ---------------------------------------------------------------------------
# Row assembler
# ---------------------------------------------------------------------------

def assemble_generated_rows(
    rule_cards: List[RuleCard],
    cross_field_data: List[dict],
    field_rules: List[FieldRule],
) -> List[GeneratedRow]:
    """
    Converts RuleCards + cross-field dicts into a flat list of GeneratedRow objects.

    For each scenario row the full row is assembled by:
      1. Starting with the baseline happy value for every field.
      2. Overriding only the field(s) under test with the scenario value.
    """
    # Build baseline: first happy value per source_column
    baseline: Dict[str, Any] = {}
    for card in rule_cards:
        if card.happy_rows:
            baseline[card.source_column] = card.happy_rows[0].get("value")

    rows: List[GeneratedRow] = []
    row_counter = 0

    # -----------------------------------------------------------------------
    # Per-field rows
    # -----------------------------------------------------------------------
    for card in rule_cards:
        field_source = card.source_column
        rule_base = f"{card.field_name}"

        for h in card.happy_rows:
            row_counter += 1
            full_row = {**baseline, field_source: h.get("value")}
            rows.append(GeneratedRow(
                row_id=f"ROW_{row_counter:04d}",
                scenario_type="HAPPY",
                target_field=card.field_name,
                rule_ref=f"{rule_base}::HAPPY",
                rule_description=card.rule_description,
                rationale=h.get("rationale", ""),
                values=full_row,
            ))

        for s in card.sad_rows:
            row_counter += 1
            rule_violated = s.get("rule_violated", "UNKNOWN_RULE")
            full_row = {**baseline, field_source: s.get("value")}
            rows.append(GeneratedRow(
                row_id=f"ROW_{row_counter:04d}",
                scenario_type="SAD",
                target_field=card.field_name,
                rule_ref=f"{rule_base}::SAD::{rule_violated.upper().replace(' ', '_')}",
                rule_description=card.rule_description,
                rationale=s.get("rationale", ""),
                values=full_row,
            ))

    # -----------------------------------------------------------------------
    # Cross-field rows
    # -----------------------------------------------------------------------
    for cf in cross_field_data:
        source_columns = cf.get("_source_columns", [])
        field_names    = cf.get("_field_names", [])
        rule_text      = cf.get("_rule_text", "CROSS_FIELD_RULE")
        rule_desc      = cf.get("rule_description", rule_text)

        for h in cf.get("happy_rows", []):
            row_counter += 1
            override = h.get("values", {})
            # Map field_name keys → source_column keys if needed
            mapped = _map_to_source_columns(override, field_names, source_columns)
            full_row = {**baseline, **mapped}
            rows.append(GeneratedRow(
                row_id=f"ROW_{row_counter:04d}",
                scenario_type="HAPPY",
                target_field=" + ".join(field_names),
                rule_ref=f"CROSS::{_slug(rule_text)}::HAPPY",
                rule_description=rule_desc,
                rationale=h.get("rationale", ""),
                values=full_row,
            ))

        for s in cf.get("sad_rows", []):
            row_counter += 1
            override = s.get("values", {})
            mapped = _map_to_source_columns(override, field_names, source_columns)
            full_row = {**baseline, **mapped}
            rule_violated = s.get("rule_violated", "CROSS_FIELD_VIOLATION")
            rows.append(GeneratedRow(
                row_id=f"ROW_{row_counter:04d}",
                scenario_type="SAD",
                target_field=" + ".join(field_names),
                rule_ref=f"CROSS::{_slug(rule_text)}::SAD::{_slug(rule_violated)}",
                rule_description=rule_desc,
                rationale=s.get("rationale", ""),
                values=full_row,
            ))

    logger.info("Assembled %d total test rows (%d HAPPY, %d SAD).",
                len(rows),
                sum(1 for r in rows if r.scenario_type == "HAPPY"),
                sum(1 for r in rows if r.scenario_type == "SAD"))
    return rows


def _map_to_source_columns(
    override: Dict[str, Any],
    field_names: List[str],
    source_columns: List[str],
) -> Dict[str, Any]:
    """Map field_name keys in override dict to their source_column equivalents."""
    name_to_src = dict(zip(field_names, source_columns))
    mapped = {}
    for k, v in override.items():
        mapped[name_to_src.get(k, k)] = v
    return mapped


def _slug(text: str) -> str:
    return re.sub(r"[^A-Z0-9_]", "_", text.upper())[:40]

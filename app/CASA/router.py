"""
router.py
---------
FastAPI endpoints for the CASA automated test data generator.

Endpoints
---------
POST /casa/testdata/generate
    Upload request as multipart/form-data with:
      - file: BinaryData (required)
      - universe: String (required)
      - maxRows: Number (optional)
    Runs the full pipeline (parse → LLM normalise → LLM generate → assemble)
    and streams back CSV BinaryData.
    On failure returns JSON: {"error": "..."}.

POST /casa/testdata/rules
    Upload the WIP mapping file and optional SAMPLEDATA file.
    Runs only phases 1-3 (parse + LLM normalise) and returns the structured
    rule schema as JSON.  Use this to review/audit what the LLM extracted
    before committing to a full test data run.

POST /casa/testdata/generate-from-rules
    Accept normalized rules JSON payload and streams back CSV BinaryData.

`/generate` and `/rules` accept multipart/form-data uploads.
`/generate-from-rules` accepts JSON.
"""

import dataclasses
import hashlib
import io
import json
import logging
import math
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.CASA.llm_data_generator import assemble_generated_rows
from app.CASA.llm_rule_normalizer import normalise_field_rules_async
from app.CASA.models import FieldRule
from app.CASA.domain_rules import normalize_field_domain
from app.CASA.output_writer import write_output
from app.CASA.rule_parser import (
    SpreadsheetSchemaError,
    load_sample_values,
    parse_wip_spreadsheet,
)

logger = logging.getLogger(__name__)

casa_testdata_router = APIRouter(prefix="/casa/testdata", tags=["CASA Test Data"])

# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------

class FieldRuleOut(BaseModel):
    field_name: str
    abbrv_field_name: Optional[str] = None
    source_column: str
    data_type: str
    max_length: Optional[int]
    min_length: Optional[int]
    required: bool
    allowed_values: Optional[List[str]]
    format_pattern: Optional[str]
    cross_field_rules: List[str]
    normalized_description: str
    example_values: List[str]


class RulePreviewDebugInfo(BaseModel):
    phase_1_parsed: bool
    phase_2_sample_loaded: bool
    phase_3_llm_normalized: bool
    total_fields: int
    error: Optional[str] = None


class RulesResponse(BaseModel):
    universe: str
    tab_name: str
    field_count: int
    fields: List[FieldRuleOut]
    debug_info: Optional[RulePreviewDebugInfo] = None


class GenerateFromRulesRequest(BaseModel):
    universe: str
    include_cross_field: bool = True
    ensure_case_coverage: bool = Field(
        default=False,
        description="Generate a row for every allowed value and applicable rule case; row-count limits are ignored.",
    )
    generation_mode: str = Field(
        default="full",
        description="quick limits LLM scope for speed, full processes all selected fields.",
    )
    generation_backend: str = Field(
        default="hybrid",
        description="Generation backend selector. Currently enforced as 'hybrid' for all requests.",
    )
    target_rows: Optional[int] = Field(
        default=None,
        gt=0,
        description="Requested row count goal. If generated rows are fewer, rows are expanded deterministically.",
    )
    max_rows: Optional[int] = Field(
        default=None,
        gt=0,
        description="Optional cap on output rows for quick testing (e.g., 1).",
    )
    use_cache: bool = True
    fields: List[FieldRuleOut]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _save_upload_to_temp(upload: UploadFile) -> str:
    """Write an UploadFile to a NamedTemporaryFile and return the path."""
    suffix = Path(upload.filename or "file.xlsx").suffix or ".xlsx"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(upload.file.read())
        return tmp.name


def _string_list_or_none(values: Optional[List[object]]) -> Optional[List[str]]:
    """Convert list values to strings and drop null/blank entries."""
    if not values:
        return None
    cleaned = [str(v).strip() for v in values if v is not None and str(v).strip()]
    return cleaned or None


def _string_list(values: List[object]) -> List[str]:
    """Convert list values to strings and drop null/blank entries."""
    return [str(v).strip() for v in values if v is not None and str(v).strip()]


def _to_field_rule(fr: FieldRuleOut) -> FieldRule:
    """Convert API rule model to the internal dataclass used by generators."""
    return FieldRule(
        field_name=fr.field_name,
        abbrv_field_name=fr.abbrv_field_name,
        source_column=fr.source_column,
        raw_rules=[fr.normalized_description] if fr.normalized_description else [],
        data_type=fr.data_type,
        max_length=fr.max_length,
        min_length=fr.min_length,
        required=fr.required,
        allowed_values=fr.allowed_values,
        format_pattern=fr.format_pattern,
        cross_field_rules=fr.cross_field_rules,
        normalized_description=fr.normalized_description,
        example_values=fr.example_values,
    )


_MIN_ROWS_PER_FIELD = 4


def _cache_root() -> Path:
    """Return cache directory for CASA testdata optimization artifacts."""
    root = Path(os.environ.get("CASA_TESTDATA_CACHE_DIR", ".cache/casa_testdata"))
    root.mkdir(parents=True, exist_ok=True)
    return root


def _stable_hash(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cache_read(namespace: str, key: str) -> Optional[Dict[str, Any]]:
    path = _cache_root() / namespace / f"{key}.json"
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _cache_write(namespace: str, key: str, payload: Dict[str, Any]) -> None:
    ns_dir = _cache_root() / namespace
    ns_dir.mkdir(parents=True, exist_ok=True)
    path = ns_dir / f"{key}.json"
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=True)
    tmp.replace(path)


def _normalization_key(fr: FieldRule) -> str:
    return _stable_hash(
        {
            "normalizer_version": "mixed-domain-v2",
            "field_name": fr.field_name,
            "source_column": fr.source_column,
            "raw_rules": fr.raw_rules,
        }
    )


def _normalization_payload(fr: FieldRule) -> Dict[str, Any]:
    return {
        "data_type": fr.data_type,
        "max_length": fr.max_length,
        "min_length": fr.min_length,
        "required": fr.required,
        "allowed_values": fr.allowed_values,
        "format_pattern": fr.format_pattern,
        "cross_field_rules": fr.cross_field_rules,
        "normalized_description": fr.normalized_description,
    }


def _apply_normalization_payload(fr: FieldRule, payload: Dict[str, Any]) -> FieldRule:
    fr.data_type = payload.get("data_type") or fr.data_type
    fr.max_length = payload.get("max_length")
    fr.min_length = payload.get("min_length")
    fr.required = payload.get("required", fr.required)
    fr.allowed_values = payload.get("allowed_values")
    fr.format_pattern = payload.get("format_pattern")
    fr.cross_field_rules = payload.get("cross_field_rules") or []
    fr.normalized_description = payload.get("normalized_description") or fr.normalized_description
    return normalize_field_domain(fr)


def _rule_card_key(fr: FieldRule, backend: str, ensure_case_coverage: bool = False) -> str:
    return _stable_hash(
        {
            "backend": backend,
            "generator_version": "mixed-domain-v2",
            "ensure_case_coverage": ensure_case_coverage,
            "field_name": fr.field_name,
            "source_column": fr.source_column,
            "data_type": fr.data_type,
            "max_length": fr.max_length,
            "min_length": fr.min_length,
            "required": fr.required,
            "allowed_values": fr.allowed_values,
            "format_pattern": fr.format_pattern,
            "normalized_description": fr.normalized_description,
            "example_values": fr.example_values,
        }
    )


def _rule_card_to_dict(card) -> Dict[str, Any]:
    return {
        "field_name": card.field_name,
        "source_column": card.source_column,
        "rule_description": card.rule_description,
        "happy_rows": card.happy_rows,
        "sad_rows": card.sad_rows,
    }


def _rule_card_from_dict(payload: Dict[str, Any]):
    from app.CASA.models import RuleCard

    return RuleCard(
        field_name=payload["field_name"],
        source_column=payload["source_column"],
        rule_description=payload.get("rule_description", ""),
        happy_rows=payload.get("happy_rows", []),
        sad_rows=payload.get("sad_rows", []),
    )


def _resolve_requested_rows(
    target_rows: Optional[int],
    max_rows: Optional[int],
    ensure_case_coverage: bool = False,
) -> Optional[int]:
    """Use target_rows when present, else treat max_rows as generation goal."""
    if ensure_case_coverage:
        return None
    return target_rows if target_rows is not None else max_rows


def _apply_row_limit(
    rows: List[Any],
    max_rows: Optional[int],
    ensure_case_coverage: bool = False,
) -> List[Any]:
    if ensure_case_coverage or max_rows is None or max_rows <= 0:
        return rows
    return rows[:max_rows]


def _effective_backend(requested_backend: str) -> str:
    """Force hybrid backend globally while keeping request compatibility."""
    backend = (requested_backend or "hybrid").strip().lower()
    if backend != "hybrid":
        logger.info("⚡ generation_backend=%s requested; enforcing backend=hybrid", backend)
    return "hybrid"


def _expand_rows_to_target(rows: List[Any], target_rows: Optional[int]) -> List[Any]:
    """Deterministically expand by cloning rows until target size is reached."""
    if not target_rows or target_rows <= 0 or len(rows) >= target_rows or not rows:
        return rows

    expanded = list(rows)
    idx = 0
    while len(expanded) < target_rows:
        base = rows[idx % len(rows)]
        new_row = dataclasses.replace(base, row_id=f"ROW_{len(expanded) + 1:04d}")
        expanded.append(new_row)
        idx += 1
    return expanded


async def _normalise_field_rules_cached(
    field_rules: List[FieldRule],
    use_cache: bool,
) -> List[FieldRule]:
    if not use_cache:
        return await normalise_field_rules_async(field_rules)

    result: List[Optional[FieldRule]] = [None] * len(field_rules)
    misses: List[Tuple[int, FieldRule, str]] = []
    hit_count = 0

    for idx, fr in enumerate(field_rules):
        key = _normalization_key(fr)
        cached = _cache_read("normalization", key)
        if cached:
            result[idx] = _apply_normalization_payload(fr, cached)
            hit_count += 1
        else:
            misses.append((idx, fr, key))

    if misses:
        normalized = await normalise_field_rules_async([m[1] for m in misses])
        for (idx, fr, key), norm_fr in zip(misses, normalized):
            result[idx] = norm_fr
            _cache_write("normalization", key, _normalization_payload(norm_fr))

    logger.info("Normalization cache: %d hits, %d misses", hit_count, len(misses))
    return [fr for fr in result if fr is not None]


async def _generate_rule_cards_by_backend(
    field_rules: List[FieldRule],
    include_cross_field: bool,
    backend: str,
    ensure_case_coverage: bool = False,
) -> Tuple[List[Any], List[dict]]:
    # Backend is globally enforced to hybrid.
    try:
        from app.CASA.oss_data_generator import generate_rule_cards_oss_async
    except ModuleNotFoundError as exc:
        raise HTTPException(
            status_code=500,
            detail=(
                "Open-source backend dependency is missing. "
                "Install requirements (missing module: faker)."
            ),
        ) from exc
    if include_cross_field:
        logger.info("⚡ Cross-field generation disabled for backend=%s", backend)
    return await generate_rule_cards_oss_async(
        field_rules,
        include_cross_field=False,
        ensure_case_coverage=ensure_case_coverage,
    )


async def _generate_rule_cards_cached(
    field_rules: List[FieldRule],
    include_cross_field: bool,
    backend: str,
    use_cache: bool,
    ensure_case_coverage: bool = False,
) -> Tuple[List[Any], List[dict]]:
    backend = _effective_backend(backend)

    # Keep behavior safe for cross-field. Those rows depend on full-card context.
    if include_cross_field or not use_cache:
        return await _generate_rule_cards_by_backend(
            field_rules, include_cross_field, backend, ensure_case_coverage
        )

    result: List[Optional[Any]] = [None] * len(field_rules)
    misses: List[Tuple[int, FieldRule, str]] = []
    hit_count = 0

    for idx, fr in enumerate(field_rules):
        key = _rule_card_key(fr, backend, ensure_case_coverage)
        cached = _cache_read(f"rule_cards_{backend}", key)
        if cached:
            result[idx] = _rule_card_from_dict(cached)
            hit_count += 1
        else:
            misses.append((idx, fr, key))

    if misses:
        miss_cards, _ = await _generate_rule_cards_by_backend(
            [m[1] for m in misses],
            include_cross_field=False,
            backend=backend,
            ensure_case_coverage=ensure_case_coverage,
        )
        for (idx, _fr, key), card in zip(misses, miss_cards):
            result[idx] = card
            _cache_write(f"rule_cards_{backend}", key, _rule_card_to_dict(card))

    logger.info("Rule-card cache (%s): %d hits, %d misses", backend, hit_count, len(misses))
    return [c for c in result if c is not None], []


def _field_limit_for_max_rows(max_rows: Optional[int], total_fields: int) -> int:
    """Estimate how many fields are needed to satisfy a row target."""
    if not max_rows or max_rows <= 0:
        return total_fields
    return max(1, min(total_fields, math.ceil(max_rows / _MIN_ROWS_PER_FIELD)))


async def _run_pipeline(
    wip_path: str,
    sample_path: Optional[str],
    universe: str,
    tab_name: str,
    include_cross_field: bool,
    generation_mode: str = "full",
    generation_backend: str = "hybrid",
    target_rows: Optional[int] = None,
    max_rows: Optional[int] = None,
    use_cache: bool = True,
    ensure_case_coverage: bool = False,
) -> tuple:
    """
    Runs the full async pipeline and returns
    (generated_rows, rule_cards, field_rules).
    """
    logger.info("=" * 70)
    logger.info("🚀 CASA Test Data Generation Pipeline Started")
    logger.info("   Universe: %s | Tab: %s", universe, tab_name)
    logger.info("=" * 70)
    
    # Phase 1 – Parse
    logger.info("📖 Phase 1: Parsing WIP spreadsheet...")
    field_rules: List[FieldRule] = parse_wip_spreadsheet(
        wip_file=wip_path,
        universe=universe,
        tab_name=tab_name,
    )
    logger.info("   ✓ Parsed %d fields", len(field_rules))
    if not field_rules:
        raise HTTPException(
            status_code=422,
            detail=f"No manual-source fields found for universe '{universe}' "
                   f"in tab '{tab_name}'. Check Column A of the WIP file.",
        )

    # Phase 2 – Enrich with sample values
    if sample_path:
        logger.info("📊 Phase 2: Loading sample data values...")
        field_rules = load_sample_values(
            sample_file=sample_path,
            field_rules=field_rules,
        )
        logger.info("   ✓ Sample data loaded")
    else:
        logger.info("📊 Phase 2: Skipped (no sample data provided)")

    # Optional targeting: limit LLM work based on requested max_rows.
    original_field_count = len(field_rules)
    requested_rows = _resolve_requested_rows(
        target_rows, max_rows, ensure_case_coverage=ensure_case_coverage
    )
    mode = (generation_mode or "full").strip().lower()
    if mode not in {"quick", "full"}:
        raise HTTPException(status_code=422, detail="generation_mode must be one of: quick, full")

    if mode == "quick":
        field_limit = _field_limit_for_max_rows(requested_rows, original_field_count)
    else:
        field_limit = original_field_count

    if field_limit < original_field_count:
        logger.info(
            "⚡ generation_mode=quick, requested_rows=%s -> limiting passes to first %d/%d fields",
            requested_rows,
            field_limit,
            original_field_count,
        )
        field_rules = field_rules[:field_limit]

    # Phase 3 – LLM rule normalisation (async, concurrent)
    logger.info("🤖 Phase 3: LLM rule normalization...")
    field_rules = await _normalise_field_rules_cached(field_rules, use_cache=use_cache)

    # Phase 4 – data generation (LLM or open-source backend)
    backend = _effective_backend(generation_backend)
    logger.info("🎲 Phase 4: Generating test data (backend=%s)...", backend)
    include_cross_field_effective = include_cross_field and field_limit == original_field_count
    if include_cross_field and not include_cross_field_effective:
        logger.info("⚡ Cross-field generation skipped in targeted mode")

    rule_cards, cross_field_data = await _generate_rule_cards_cached(
        field_rules,
        include_cross_field=include_cross_field_effective,
        backend=backend,
        use_cache=use_cache,
        ensure_case_coverage=ensure_case_coverage,
    )
    logger.info("   ✓ Generated %d rule cards (%d cross-field)", 
                len(rule_cards), len(cross_field_data))

    # Phase 5 – Assemble rows
    logger.info("📝 Phase 5: Assembling output rows...")
    generated_rows = assemble_generated_rows(
        rule_cards=rule_cards,
        cross_field_data=cross_field_data,
        field_rules=field_rules,
    )
    generated_rows = _expand_rows_to_target(generated_rows, requested_rows)
    logger.info("   ✓ Assembled %d test rows", len(generated_rows))
    logger.info("=" * 70)

    return generated_rows, rule_cards, field_rules


# ---------------------------------------------------------------------------
# POST /casa/testdata/generate
# ---------------------------------------------------------------------------

@casa_testdata_router.post(
    "/",
    include_in_schema=False,
)
@casa_testdata_router.post(
    "/generate",
    summary="Generate test data CSV",
    response_description="Binary CSV file on success, { error: string } on failure",
)
async def generate_testdata(
    file: Optional[UploadFile] = File(
        None,
        alias="file",
        description="WIP mapping file (BinaryData)",
    ),
    wip_file: Optional[UploadFile] = File(
        None,
        description="Legacy request key. Prefer `file`.",
    ),
    universe: Optional[str] = Form(None, description="Universe / table name to filter (Col A). E.g. CDAG_Table03_PYMT_D"),
    sample_file: Optional[UploadFile] = File(None, description="Manual SAMPLEDATA xlsx for grounding (optional)"),
    tab_name: str = Form("CDAG_S2T_Mapping", description="Worksheet name in the WIP workbook"),
    include_cross_field: bool = Form(True, description="Include cross-field rule scenario rows"),
    generation_mode: str = Form("full", description="quick limits LLM scope for speed, full processes all selected fields"),
    generation_backend: str = Form(
        "hybrid",
        description="Backend selector. Currently enforced as 'hybrid' for all requests.",
    ),
    target_rows: Optional[int] = Form(None, description="Requested row count goal; expands deterministically when needed"),
    max_rows: Optional[int] = Form(None, description="Optional cap on output rows for quick testing (e.g., 1)"),
    maxRows: Optional[int] = Form(None, alias="maxRows", description="UI request key for max row cap"),
    use_cache: bool = Form(True, description="Enable normalization/rule-card cache for repeated runs"),
    ensure_case_coverage: bool = Form(
        False,
        description="Generate a row for every allowed value and applicable rule case; row-count limits are ignored.",
    ),
):
    """
    Full pipeline: parse WIP → LLM normalise rules → LLM generate happy/sad data →
    assemble rows → return TestData CSV.
    """
    selected_wip = file or wip_file
    if selected_wip is None:
        return JSONResponse(status_code=422, content={"error": "file is required"})
    if not universe:
        return JSONResponse(status_code=422, content={"error": "universe is required"})

    effective_max_rows = maxRows if maxRows is not None else max_rows

    wip_path    = _save_upload_to_temp(selected_wip)
    sample_path = _save_upload_to_temp(sample_file) if sample_file else None

    try:
        generated_rows, rule_cards, field_rules = await _run_pipeline(
            wip_path=wip_path,
            sample_path=sample_path,
            universe=universe,
            tab_name=tab_name,
            include_cross_field=include_cross_field,
            generation_mode=generation_mode,
            generation_backend=generation_backend,
            target_rows=target_rows,
            max_rows=effective_max_rows,
            use_cache=use_cache,
            ensure_case_coverage=ensure_case_coverage,
        )
        generated_rows = _apply_row_limit(
            generated_rows,
            effective_max_rows,
            ensure_case_coverage=ensure_case_coverage,
        )
    except HTTPException as exc:
        return JSONResponse(status_code=exc.status_code, content={"error": str(exc.detail)})
    except SpreadsheetSchemaError as exc:
        return JSONResponse(status_code=422, content={"error": str(exc)})
    except Exception as exc:
        logger.exception("Test data generation pipeline failed")
        return JSONResponse(status_code=500, content={"error": f"Pipeline error: {str(exc)}"})
    finally:
        # Clean up temp files
        for p in filter(None, [wip_path, sample_path]):
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:
                pass

    # Write to an in-memory buffer so nothing touches the filesystem
    with tempfile.NamedTemporaryFile(delete=False, suffix=".csv") as tmp_out:
        tmp_out_path = tmp_out.name

    try:
        write_output(
            rows=generated_rows,
            field_rules=field_rules,
            output_path=tmp_out_path,
        )
        with open(tmp_out_path, "rb") as fh:
            csv_bytes = fh.read()
    finally:
        Path(tmp_out_path).unlink(missing_ok=True)

    happy_count = sum(1 for r in generated_rows if r.scenario_type == "HAPPY")
    sad_count   = sum(1 for r in generated_rows if r.scenario_type == "SAD")
    filename    = f"{universe}_testdata_{len(generated_rows)}rows.csv"

    logger.info(
        "Generated %d rows (%d HAPPY / %d SAD) for universe '%s'.",
        len(generated_rows), happy_count, sad_count, universe,
    )

    return StreamingResponse(
        io.BytesIO(csv_bytes),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Total-Rows":   str(len(generated_rows)),
            "X-Happy-Rows":   str(happy_count),
            "X-Sad-Rows":     str(sad_count),
            "X-Fields-Count": str(len(rule_cards)),
        },
    )


# ---------------------------------------------------------------------------
# POST /casa/testdata/rules
# ---------------------------------------------------------------------------

@casa_testdata_router.post(
    "/rules",
    response_model=RulesResponse,
    summary="Preview extracted & normalised field rules",
    response_description="Structured rule schema for all manual-source fields in the universe",
)
async def preview_rules(
    wip_file: UploadFile = File(..., description="S2T WIP mapping xlsx"),
    universe: str = Form(..., description="Universe / table name to filter (Col A)"),
    sample_file: Optional[UploadFile] = File(None, description="Manual SAMPLEDATA xlsx (optional)"),
    tab_name: str = Form("CDAG_S2T_Mapping", description="Worksheet name in the WIP workbook"),
):
    """
    Runs only Phase 1 (parse) + Phase 2 (sample enrichment) + Phase 3 (LLM normalise).
    Returns the structured rule schema as JSON.

    Use this endpoint to **review** what the LLM extracted from the WIP before
    running the full `/generate` call.  The `normalized_description` per field tells
    you exactly what rules the data generator will exercise.
    """
    wip_path    = _save_upload_to_temp(wip_file)
    sample_path = _save_upload_to_temp(sample_file) if sample_file else None
    
    # Track progress for debug_info
    debug_info = {
        "phase_1_parsed": False,
        "phase_2_sample_loaded": False,
        "phase_3_llm_normalized": False,
        "total_fields": 0,
        "error": None,
    }

    try:
        logger.info("📖 Phase 1: Parsing WIP spreadsheet... (universe=%s)", universe)
        field_rules: List[FieldRule] = parse_wip_spreadsheet(
            wip_file=wip_path,
            universe=universe,
            tab_name=tab_name,
        )
        debug_info["phase_1_parsed"] = True
        debug_info["total_fields"] = len(field_rules)
        logger.info("   ✓ Parsed %d fields", len(field_rules))
        
        if not field_rules:
            raise HTTPException(
                status_code=422,
                detail=f"No manual-source fields found for universe '{universe}' in tab '{tab_name}'.",
            )

        if sample_path:
            logger.info("📊 Phase 2: Loading sample data values...")
            field_rules = load_sample_values(sample_file=sample_path, field_rules=field_rules)
            debug_info["phase_2_sample_loaded"] = True
            logger.info("   ✓ Sample data loaded")
        else:
            logger.info("📊 Phase 2: Skipped (no sample file)")
            debug_info["phase_2_sample_loaded"] = True  # Mark as complete even if skipped

        logger.info("🤖 Phase 3: LLM rule normalization (concurrent)...")
        field_rules = await normalise_field_rules_async(field_rules)
        debug_info["phase_3_llm_normalized"] = True
        logger.info("   ✓ LLM normalization complete")

    except HTTPException:
        raise
    except SpreadsheetSchemaError as exc:
        debug_info["error"] = str(exc)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        debug_info["error"] = str(exc)
        logger.exception("Rule preview failed")
        raise HTTPException(status_code=500, detail=f"Rule extraction error: {str(exc)}")
    finally:
        for p in filter(None, [wip_path, sample_path]):
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:
                pass

    return RulesResponse(
        universe=universe,
        tab_name=tab_name,
        field_count=len(field_rules),
        fields=[
            FieldRuleOut(
                field_name=fr.field_name,
                abbrv_field_name=fr.abbrv_field_name,
                source_column=fr.source_column,
                data_type=fr.data_type,
                max_length=fr.max_length,
                min_length=fr.min_length,
                required=fr.required,
                allowed_values=_string_list_or_none(fr.allowed_values),
                format_pattern=fr.format_pattern,
                cross_field_rules=_string_list(fr.cross_field_rules),
                normalized_description=fr.normalized_description,
                example_values=_string_list(fr.example_values),
            )
            for fr in field_rules
        ],
        debug_info=debug_info,
    )


# ---------------------------------------------------------------------------
# POST /casa/testdata/generate-from-rules
# ---------------------------------------------------------------------------

@casa_testdata_router.post(
    "/generate-from-rules",
    summary="Generate test data from normalized rules JSON",
    response_description="CSV with TestData rows",
)
async def generate_from_rules(payload: GenerateFromRulesRequest):
    """
    Single-call generation endpoint.

    Accepts the normalized field rules JSON (same structure returned by /rules)
    and generates the test-data CSV directly.
    """
    if not payload.fields:
        raise HTTPException(status_code=422, detail="At least one field rule is required")

    field_rules = [_to_field_rule(fr) for fr in payload.fields]
    requested_rows = _resolve_requested_rows(
        payload.target_rows,
        payload.max_rows,
        ensure_case_coverage=payload.ensure_case_coverage,
    )

    mode = (payload.generation_mode or "full").strip().lower()
    if mode not in {"quick", "full"}:
        raise HTTPException(status_code=422, detail="generation_mode must be one of: quick, full")

    if mode == "quick":
        field_limit = _field_limit_for_max_rows(requested_rows, len(field_rules))
    else:
        field_limit = len(field_rules)

    if field_limit < len(field_rules):
        logger.info(
            "⚡ generation_mode=quick, requested_rows=%s -> limiting passes to first %d/%d fields",
            requested_rows,
            field_limit,
            len(field_rules),
        )
        field_rules = field_rules[:field_limit]

    try:
        backend = _effective_backend(payload.generation_backend)
        logger.info("🎲 Generating from provided rules JSON (%d fields)...", len(field_rules))
        include_cross_field_effective = payload.include_cross_field and field_limit == len(payload.fields)
        if payload.include_cross_field and not include_cross_field_effective:
            logger.info("⚡ Cross-field generation skipped in targeted mode")

        rule_cards, cross_field_data = await _generate_rule_cards_cached(
            field_rules,
            include_cross_field=include_cross_field_effective,
            backend=backend,
            use_cache=payload.use_cache,
            ensure_case_coverage=payload.ensure_case_coverage,
        )

        generated_rows = assemble_generated_rows(
            rule_cards=rule_cards,
            cross_field_data=cross_field_data,
            field_rules=field_rules,
        )
        generated_rows = _expand_rows_to_target(generated_rows, requested_rows)

        generated_rows = _apply_row_limit(
            generated_rows,
            payload.max_rows,
            ensure_case_coverage=payload.ensure_case_coverage,
        )
    except Exception as exc:
        logger.exception("Generate-from-rules failed")
        raise HTTPException(status_code=500, detail=f"Generate-from-rules error: {str(exc)}")

    with tempfile.NamedTemporaryFile(delete=False, suffix=".csv") as tmp_out:
        tmp_out_path = tmp_out.name

    try:
        write_output(
            rows=generated_rows,
            field_rules=field_rules,
            output_path=tmp_out_path,
        )
        with open(tmp_out_path, "rb") as fh:
            csv_bytes = fh.read()
    finally:
        Path(tmp_out_path).unlink(missing_ok=True)

    happy_count = sum(1 for r in generated_rows if r.scenario_type == "HAPPY")
    sad_count = sum(1 for r in generated_rows if r.scenario_type == "SAD")
    filename = f"{payload.universe}_testdata_{len(generated_rows)}rows.csv"

    return StreamingResponse(
        io.BytesIO(csv_bytes),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Total-Rows": str(len(generated_rows)),
            "X-Happy-Rows": str(happy_count),
            "X-Sad-Rows": str(sad_count),
            "X-Fields-Count": str(len(rule_cards)),
        },
    )

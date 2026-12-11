"""
oss_data_generator.py
---------------------
Open-source synthetic data generation backend.

This module intentionally avoids LLM calls and cross-field/correlation logic.
It generates per-field happy/sad values from normalized rules using Faker and
deterministic transformations.
"""

import asyncio
import logging
import random
import re
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Tuple

from faker import Faker

from app.CASA.models import FieldRule, RuleCard
from app.CASA.domain_rules import normalize_field_domain

logger = logging.getLogger(__name__)

_faker = Faker("en_US")
_TEMPORAL_PATTERN_TOKEN = re.compile(
    r"AM/PM|am/pm|CCYY|YYYY|yyyy|MMMM|MMM|YY|yy|MM|mm|DD|dd|HH|hh|ss|SS"
)
_STRFTIME_PATTERN_TOKEN = re.compile(r"%(?:Y|y|m|d|H|I|M|S|p)")


def _trim_to_max(value: Any, max_length: int | None) -> Any:
    if value is None or max_length is None:
        return value
    as_text = str(value)
    if len(as_text) <= max_length:
        return value
    return as_text[:max_length]


def _valid_string_value(fr: FieldRule) -> str:
    if fr.allowed_values:
        return str(fr.allowed_values[0])

    name = fr.field_name.lower()
    if "first" in name and "name" in name:
        value = _faker.first_name()
    elif "last" in name and "name" in name:
        value = _faker.last_name()
    elif "name" in name:
        value = _faker.name().replace(" ", "")
    elif "email" in name:
        value = _faker.email()
    elif "city" in name:
        value = _faker.city()
    elif "state" in name:
        value = _faker.state_abbr()
    elif "zip" in name:
        value = _faker.postcode()
    elif "phone" in name:
        value = _faker.msisdn()[:10]
    elif "date" in name:
        value = date.today().strftime("%Y-%m-%d")
    elif "id" in name or "number" in name or "num" in name:
        value = str(_faker.random_int(min=10000, max=99999))
    else:
        value = _faker.lexify(text="????????")

    if fr.min_length and len(value) < fr.min_length:
        value = value.ljust(fr.min_length, "X")
    value = _trim_to_max(value, fr.max_length)
    return str(value)


def _valid_numeric_value(fr: FieldRule) -> int | float:
    if fr.allowed_values:
        candidate = fr.allowed_values[0]
        try:
            return int(candidate) if fr.data_type == "integer" else float(candidate)
        except Exception:
            pass

    if fr.data_type == "integer":
        digits = min(fr.max_length or 6, 9)
        lower = 10 ** max(0, digits - 2)
        upper = (10**digits) - 1
        return random.randint(lower, upper)

    # decimal
    val = Decimal(str(random.uniform(10, 9999))).quantize(Decimal("0.01"))
    return float(val)


def _is_temporal_pattern(value: str) -> bool:
    return bool(_TEMPORAL_PATTERN_TOKEN.search(value) or _STRFTIME_PATTERN_TOKEN.search(value))


def _temporal_pattern(fr: FieldRule) -> str | None:
    if fr.format_pattern:
        return fr.format_pattern.strip()
    if fr.allowed_values:
        candidate = str(fr.allowed_values[0]).strip()
        if _is_temporal_pattern(candidate):
            return candidate
    return None


def _format_temporal_value(value: date | time | datetime, pattern: str | None, kind: str) -> str:
    defaults = {
        "date": "%Y-%m-%d",
        "time": "%H:%M:%S",
        "timestamp": "%Y-%m-%d %H:%M:%S",
    }
    if not pattern:
        return value.strftime(defaults[kind])
    pattern = re.sub(r"\s+(?:military(?:\s+time)?|\(24-hour[^)]*\))\s*$", "", pattern, flags=re.IGNORECASE)
    if _STRFTIME_PATTERN_TOKEN.search(pattern):
        return value.strftime(pattern)

    hour_token = next(
        (match.start() for match in _TEMPORAL_PATTERN_TOKEN.finditer(pattern)
         if match.group() in {"HH", "hh"}),
        None,
    )

    def replace_token(match: re.Match[str]) -> str:
        token = match.group()
        if token in {"CCYY", "YYYY", "yyyy"}:
            return "%Y"
        if token in {"YY", "yy"}:
            return "%y"
        if token == "MMMM":
            return "%B"
        if token == "MMM":
            return "%b"
        if token in {"MM", "mm"}:
            is_minutes = kind == "time" or (
                kind == "timestamp" and hour_token is not None and match.start() > hour_token
            )
            return "%M" if is_minutes else "%m"
        if token in {"DD", "dd"}:
            return "%d"
        if token == "HH":
            return "%H"
        if token == "hh":
            return "%I"
        if token in {"ss", "SS"}:
            return "%S"
        return "%p"

    formatted_pattern, replacements = _TEMPORAL_PATTERN_TOKEN.subn(replace_token, pattern)
    if not replacements:
        logger.warning(
            "Unsupported temporal format pattern %r for %s; using the default format",
            pattern,
            kind,
        )
        formatted_pattern = defaults[kind]
    return value.strftime(formatted_pattern)


def _valid_temporal_value(fr: FieldRule, kind: str) -> str:
    pattern = _temporal_pattern(fr)

    if kind == "date":
        value: date | time | datetime = date.today() - timedelta(days=random.randint(0, 3650))
    elif kind == "time":
        value = time(
            hour=random.randrange(24),
            minute=random.randrange(60),
            second=random.randrange(60),
        )
    else:
        value = datetime.combine(
            date.today() - timedelta(days=random.randint(0, 3650)),
            time(
                hour=random.randrange(24),
                minute=random.randrange(60),
                second=random.randrange(60),
            ),
        )
    return _format_temporal_value(value, pattern, kind)


def _valid_date_value(fr: FieldRule) -> str:
    return _valid_temporal_value(fr, "date")


def _valid_time_value(fr: FieldRule) -> str:
    return _valid_temporal_value(fr, "time")


def _temporal_kind(fr: FieldRule) -> str | None:
    dtype = re.sub(r"[\s-]+", "_", (fr.data_type or "string").lower())
    explicit_types = {
        "date": "date",
        "time": "time",
        "timestamp": "timestamp",
        "datetime": "timestamp",
        "date_time": "timestamp",
    }
    if dtype in explicit_types:
        return explicit_types[dtype]
    if dtype != "string":
        return None

    name = fr.field_name.casefold()
    if "timestamp" in name or "datetime" in name:
        return "timestamp"

    pattern = _temporal_pattern(fr) or ""
    has_date = bool(re.search(r"YYYY|yyyy|YY|yy|MM|DD|dd|%[Yymd]", pattern))
    has_time = bool(re.search(r"HH|hh|ss|SS|AM/PM|am/pm|%[HIMSp]", pattern))
    if has_date and has_time:
        return "timestamp"
    if re.search(r"\bdate\b", name) or has_date:
        return "date"
    if re.search(r"\btime\b", name) or has_time:
        return "time"
    return None


def _valid_timestamp_value(fr: FieldRule) -> str:
    return _valid_temporal_value(fr, "timestamp")


def _valid_boolean_value(fr: FieldRule) -> bool | str:
    if fr.allowed_values:
        return str(fr.allowed_values[0])
    return random.choice([True, False])


def _valid_value(fr: FieldRule) -> Any:
    fr = normalize_field_domain(replace(fr))
    dtype = re.sub(r"[\s-]+", "_", (fr.data_type or "string").lower())
    if dtype == "numeric_string":
        width = len(fr.format_pattern or "")
        return str(random.randrange(10**width)).zfill(width)
    temporal_kind = _temporal_kind(fr)
    if temporal_kind:
        return _valid_temporal_value(fr, temporal_kind)
    if dtype == "integer" or dtype == "decimal":
        return _valid_numeric_value(fr)
    if dtype == "boolean":
        return _valid_boolean_value(fr)
    return _valid_string_value(fr)


def _invalid_from_rule(fr: FieldRule, valid_value: Any) -> List[Dict[str, Any]]:
    sad_rows: List[Dict[str, Any]] = []
    as_text = "" if valid_value is None else str(valid_value)

    if fr.required:
        sad_rows.append(
            {
                "value": None,
                "rule_violated": "REQUIRED",
                "rationale": "Missing required value.",
            }
        )

    if fr.max_length and fr.max_length > 0:
        overflow = "X" * (fr.max_length + 1)
        sad_rows.append(
            {
                "value": overflow,
                "rule_violated": "MAX_LENGTH",
                "rationale": "Exceeds max length constraint.",
            }
        )

    if fr.min_length and fr.min_length > 1:
        underflow = "X" * (fr.min_length - 1)
        sad_rows.append(
            {
                "value": underflow,
                "rule_violated": "MIN_LENGTH",
                "rationale": "Shorter than min length constraint.",
            }
        )

    if fr.allowed_values:
        allowed = {str(value) for value in fr.allowed_values if value is not None}
        forbidden = next(
            (candidate for candidate in ("INVALID_VALUE", "NOT_ALLOWED", "__INVALID__")
             if candidate not in allowed),
            "INVALID_VALUE_1",
        )
        while forbidden in allowed:
            forbidden = f"INVALID_VALUE_{int(forbidden.rsplit('_', 1)[-1]) + 1}"
        sad_rows.append(
            {
                "value": forbidden,
                "rule_violated": "ALLOWED_VALUES",
                "rationale": "Value is outside allowed set.",
            }
        )

    if fr.format_pattern:
        pattern = fr.format_pattern.strip()
        if pattern == "YYYY-MM-DD":
            bad = "13/40/2026"
        elif re.search(r"\\d", pattern):
            bad = "ABC"
        else:
            bad = "BAD_FORMAT"
        sad_rows.append(
            {
                "value": bad,
                "rule_violated": "FORMAT_PATTERN",
                "rationale": "Intentionally violates declared format pattern.",
            }
        )

    # Guarantee at least one sad row so QA gets a negative case.
    if not sad_rows:
        sad_rows.append(
            {
                "value": f"{as_text}_BAD" if as_text else "BAD",
                "rule_violated": "NEGATIVE_CASE",
                "rationale": "Generic negative case when no explicit constraints are present.",
            }
        )

    return sad_rows


def _build_rule_card(fr: FieldRule, ensure_case_coverage: bool = False) -> RuleCard:
    fr = normalize_field_domain(replace(fr))
    allowed_values = []
    seen_values = set()
    for raw_value in fr.allowed_values or []:
        value = str(raw_value).strip()
        if not value or value in seen_values:
            continue
        if _temporal_kind(fr) and _is_temporal_pattern(value):
            continue
        seen_values.add(value)
        allowed_values.append(value)

    mixed_domain = bool(_temporal_kind(fr)) or fr.data_type == "numeric_string"
    if ensure_case_coverage and allowed_values and not mixed_domain:
        happy_rows = [
            {"value": value, "rationale": f"Exercises allowed value {value}."}
            for value in allowed_values
        ]
        v1 = allowed_values[0]
    else:
        v1 = _valid_value(fr)
        v2 = _valid_value(fr)
        v3 = _valid_value(fr)
        happy_rows = [
            {"value": v1, "rationale": "Typical valid value."},
            {"value": v2, "rationale": "Alternate valid value."},
            {"value": v3, "rationale": "Additional valid variety."},
        ]

    if mixed_domain:
        happy_rows.extend(
            {"value": value, "rationale": f"Exercises permitted literal {value}."}
            for value in allowed_values
            if value not in {str(row["value"]) for row in happy_rows}
        )

    sad_rows = _invalid_from_rule(fr, v1)
    return RuleCard(
        field_name=fr.field_name,
        source_column=fr.source_column,
        rule_description=fr.normalized_description or "Synthetic rule-based generation",
        happy_rows=happy_rows,
        sad_rows=sad_rows,
    )


async def generate_rule_cards_oss_async(
    field_rules: List[FieldRule],
    include_cross_field: bool = False,
    ensure_case_coverage: bool = False,
) -> Tuple[List[RuleCard], List[dict]]:
    """
    Open-source backend for per-field synthetic generation.

    Cross-field is intentionally disabled for now.
    """
    if include_cross_field:
        logger.info("Open-source backend: cross-field generation is disabled in current mode")

    logger.info("🧪 Open-source synthetic generation for %d fields...", len(field_rules))

    # Keep async signature, but generation itself is CPU-local and quick.
    await asyncio.sleep(0)
    cards = [
        _build_rule_card(fr, ensure_case_coverage=ensure_case_coverage)
        for fr in field_rules
    ]
    return cards, []

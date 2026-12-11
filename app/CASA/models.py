from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class FieldRule:
    """Structured validation rules for one output field extracted from the WIP S2T mapping sheet."""

    field_name: str                             # Output field name  (Col C)
    source_column: str                          # Manual source column name (Col L)
    raw_rules: List[str]                        # Raw rule text collected from WIP cols D-L
    abbrv_field_name: Optional[str] = None      # Abbrv Field Name (used for output headers)

    # Normalised by LLM
    data_type: str = "string"                   # string | integer | decimal | date | time | timestamp | boolean
    max_length: Optional[int] = None
    min_length: Optional[int] = None
    required: bool = False
    allowed_values: Optional[List[str]] = None
    format_pattern: Optional[str] = None        # e.g. "YYYY-MM-DD", "^\d{9}$"
    cross_field_rules: List[str] = field(default_factory=list)
    normalized_description: str = ""            # Human-readable LLM summary of all rules

    # Grounding context from SAMPLEDATA
    example_values: List[Any] = field(default_factory=list)


@dataclass
class RuleCard:
    """LLM-generated test cases for a single field.  Happy + sad rows, each with a rationale."""

    field_name: str
    source_column: str
    rule_description: str

    # Each item: {"value": ..., "rationale": ...}
    happy_rows: List[Dict[str, Any]] = field(default_factory=list)

    # Each item: {"value": ..., "rule_violated": ..., "rationale": ...}
    sad_rows: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class GeneratedRow:
    """One complete test data row ready to write to the output CSV file."""

    row_id: str
    scenario_type: str          # "HAPPY" | "SAD"
    target_field: str           # Which field this row is testing
    rule_ref: str               # e.g. "PYMT_AMT::MAX_LENGTH_EXCEEDED"
    rule_description: str
    rationale: str
    values: Dict[str, Any]      # Full row keyed by source_column name

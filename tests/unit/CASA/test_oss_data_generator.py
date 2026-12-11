from datetime import datetime

from app.CASA.router import _apply_normalization_payload, _apply_row_limit, _resolve_requested_rows
from app.CASA.llm_rule_normalizer import _apply_normalised
from app.CASA.models import FieldRule
from app.CASA.oss_data_generator import _build_rule_card, _valid_value, _format_temporal_value


def _rule(data_type: str, format_pattern: str | None) -> FieldRule:
    return FieldRule(
        field_name="TEST_FIELD",
        source_column="TEST_FIELD",
        raw_rules=[],
        data_type=data_type,
        format_pattern=format_pattern,
    )


def test_date_value_uses_declared_format():
    value = _valid_value(_rule("date", "YYYY/mm/dd"))

    assert datetime.strptime(value, "%Y/%m/%d")


def test_time_value_uses_declared_format():
    value = _valid_value(_rule("time", "HH:mm:ss"))

    assert datetime.strptime(value, "%H:%M:%S")


def test_timestamp_value_uses_declared_format():
    value = _valid_value(_rule("timestamp", "YYYY-MM-DD HH:mm:ss"))

    assert datetime.strptime(value, "%Y-%m-%d %H:%M:%S")


def test_format_mask_in_allowed_values_is_not_returned_as_data():
    rule = _rule("date", None)
    rule.allowed_values = ["YYYY/mm/dd"]

    value = _valid_value(rule)

    assert value != "YYYY/mm/dd"
    assert datetime.strptime(value, "%Y/%m/%d")


def test_date_format_is_applied_when_normalizer_returns_string_type():
    rule = _rule("string", "YYYY/mm/dd")
    rule.field_name = "Date the grievance was received"

    value = _valid_value(rule)

    assert datetime.strptime(value, "%Y/%m/%d")


def test_boolean_generation_remains_supported():
    assert isinstance(_valid_value(_rule("boolean", None)), bool)


def test_llm_null_allowed_entries_do_not_crash_or_become_none_literals():
    rule = _rule("date", "CCYY/MM/DD")
    rule.allowed_values = [None, "Date", "", 20251010]

    card = _build_rule_card(rule, ensure_case_coverage=True)

    for row in card.happy_rows:
        assert datetime.strptime(row["value"], "%Y/%m/%d")


def test_llm_numeric_enum_entries_are_converted_to_strings():
    rule = _rule("string", None)
    rule.allowed_values = [None, 1, 2, ""]

    card = _build_rule_card(rule, ensure_case_coverage=True)

    assert [row["value"] for row in card.happy_rows] == ["1", "2"]


def test_coverage_mode_generates_each_allowed_value_and_an_invalid_value():
    rule = _rule("string", None)
    rule.allowed_values = ["Y", "N", "Y"]

    card = _build_rule_card(rule, ensure_case_coverage=True)

    assert [row["value"] for row in card.happy_rows] == ["Y", "N"]
    invalid_values = [row["value"] for row in card.sad_rows]
    assert invalid_values
    assert all(value not in {"Y", "N"} for value in invalid_values)


def test_default_generation_keeps_existing_happy_row_count():
    rule = _rule("string", None)
    rule.allowed_values = ["Y", "N"]

    card = _build_rule_card(rule)

    assert len(card.happy_rows) == 3
    assert [row["value"] for row in card.happy_rows] == ["Y", "Y", "Y"]


def test_coverage_mode_ignores_requested_and_max_row_limits():
    rows = ["case-1", "case-2", "case-3"]

    assert _resolve_requested_rows(20, 2, ensure_case_coverage=True) is None
    assert _apply_row_limit(rows, 2, ensure_case_coverage=True) == rows
    assert _apply_row_limit(rows, 2) == rows[:2]


def test_workbook_temporal_formats():
    value = datetime(2025, 10, 10, 14, 37, 42)
    assert _format_temporal_value(value, "CCYY/MM/DD", "date") == "2025/10/10"
    assert _format_temporal_value(value, "HH:MM:SS military", "time") == "14:37:42"
    assert _format_temporal_value(value, "HH:MM:SS (24-hour clock)", "time") == "14:37:42"


def test_date_instruction_and_sentinel_generate_real_dates():
    rule = _rule("date", "CCYY/MM/DD")
    rule.raw_rules = ['allowed_values: Date; "None"\nWhen date is provided, date must be valid']
    rule.allowed_values = ["Date", "None", "date must be valid"]
    for coverage in (False, True):
        card = _build_rule_card(rule, ensure_case_coverage=coverage)
        values = [row["value"] for row in card.happy_rows]
        assert "None" in values
        assert "Date" not in values
        for value in values:
            if value != "None":
                assert datetime.strptime(value, "%Y/%m/%d")


def test_pbp_instruction_generates_padded_numeric_strings(monkeypatch):
    rule = _rule("string", r"^(NONE|\d{3,4})$")
    rule.raw_rules = ['format_pattern: CHAR (INTEGER values left pad to 3 digits with "0")',
                      'allowed_values: 3 digit integer, NONE']
    rule.allowed_values = ["3 digit integer", "NONE"]
    monkeypatch.setattr("app.CASA.oss_data_generator.random.randrange", lambda limit: 1)
    for coverage in (False, True):
        card = _build_rule_card(rule, ensure_case_coverage=coverage)
        assert {row["value"] for row in card.happy_rows} == {"001", "NONE"}


def test_llm_and_cached_rules_cannot_restore_instruction_literals():
    for apply_payload in (_apply_normalised, _apply_normalization_payload):
        rule = _rule("date", "CCYY/MM/DD")
        rule.raw_rules = ['format_pattern: CCYY/MM/DD', 'allowed_values: Date; "None"']
        result = apply_payload(rule, {
            "data_type": "string",
            "format_pattern": "YYYY-MM-DD",
            "allowed_values": ["Date", "None", "date must be valid"],
        })

        assert result.data_type == "date"
        assert result.format_pattern == "CCYY/MM/DD"
        assert result.allowed_values == ["None"]
        assert datetime.strptime(_valid_value(result), "%Y/%m/%d")
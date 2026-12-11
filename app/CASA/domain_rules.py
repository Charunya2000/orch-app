import re

from app.CASA.models import FieldRule


def normalize_field_domain(rule: FieldRule) -> FieldRule:
    rule.raw_rules = [str(value).strip() for value in rule.raw_rules
                      if value is not None and str(value).strip()]
    rule.allowed_values = [str(value).strip() for value in rule.allowed_values or []
                           if value is not None and str(value).strip()] or None
    metadata = "\n".join(rule.raw_rules + list(rule.allowed_values or []))
    source_format = next(
        (text.partition(":")[2].strip() for text in rule.raw_rules
         if text.startswith("format_pattern:")),
        None,
    )
    misplaced_pattern = next(
        (str(value) for value in rule.allowed_values or []
         if re.fullmatch(r"(?:CCYY|YYYY|yyyy|YY|yy)[/.-](?:MM|mm)[/.-](?:DD|dd)|(?:HH|hh):(?:MM|mm):(?:SS|ss)", str(value))),
        "",
    )
    pattern = source_format or rule.format_pattern or misplaced_pattern
    width_match = re.search(r"\b(\d{1,2})[ -]+digit\b", metadata, re.IGNORECASE)
    temporal_match = re.search(
        r"(?:CCYY|YYYY|yyyy|YY|yy)[/.-](?:MM|mm)[/.-](?:DD|dd)|(?:HH|hh):(?:MM|mm):(?:SS|ss)",
        pattern,
    )
    kind = (rule.data_type or "string").strip().lower()
    if temporal_match:
        has_date = bool(re.search(r"CCYY|YYYY|yyyy|YY|yy", pattern))
        has_time = bool(re.search(r"HH|hh", pattern))
        kind = "timestamp" if has_date and has_time else "date" if has_date else "time"
    if kind in {"date", "time", "datetime", "timestamp", "date_time"}:
        rule.data_type = kind
        if temporal_match:
            matches = list(re.finditer(
                r"(?:CCYY|YYYY|yyyy|YY|yy)[/.-](?:MM|mm)[/.-](?:DD|dd)|(?:HH|hh):(?:MM|mm):(?:SS|ss)",
                pattern,
            ))
            rule.format_pattern = pattern[matches[0].start():matches[-1].end()]
        literals = []
        allowed_metadata = "\n".join(
            text.partition(":")[2] for text in rule.raw_rules
            if text.startswith("allowed_values:")
        ) or "\n".join(rule.allowed_values or [])
        sentinel = re.search(r"\bnone\b", allowed_metadata, re.IGNORECASE)
        if sentinel:
            literals.append(sentinel.group())
        for value in rule.allowed_values or []:
            text = str(value).strip().strip('"\'')
            if re.fullmatch(r"\d{4}[/.-]\d{2}[/.-]\d{2}(?:[ T]\d{2}:\d{2}:\d{2})?|\d{2}:\d{2}:\d{2}", text):
                if text not in literals:
                    literals.append(text)
        rule.allowed_values = literals or None
    elif width_match and re.search(r"integer|digit", metadata, re.IGNORECASE):
        width = int(width_match.group(1))
        if 1 <= width <= 18:
            rule.data_type = "numeric_string"
            rule.format_pattern = "0" * width
            rule.allowed_values = [
                str(value).strip().strip('"\'') for value in rule.allowed_values or []
                if str(value).strip().strip('"\'').casefold() == "none"
                or re.fullmatch(r"\d{" + str(width) + r"}", str(value).strip())
            ] or None
    return rule
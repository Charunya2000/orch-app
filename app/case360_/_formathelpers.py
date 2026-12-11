import json
import re
from html import escape
from datetime import datetime
from dateutil.relativedelta import relativedelta

# --- Markdown Sanitizer & Finalizer ---
MARKDOWN_DISCLAIMER = "*Disclaimer: AI-generated response; may be incomplete or inaccurate.*"

HEADING_LABELS = {
    "recommendation",
    "recommendations",
    "summary",
    "key findings",
    "details",
    "billing details",
    "running balance summary",
    "refund details",
    "notes",
    "next steps",
    "additional notes",
    "additional notes (if applicable)",
}


def _rows_to_html_table(rows: list[dict], title: str = "") -> str:
    """Convert a list of dictionaries into a titled HTML table string."""
    title_prefix = ""
    if isinstance(title, str) and title.strip():
        clean_title = title.strip().lstrip("#").strip()
        title_prefix = f"### {clean_title}\n\n"

    if not rows:
        return title_prefix + "No data available."

    columns: list[str] = []
    for row in rows:
        if isinstance(row, dict):
            for key in row.keys():
                if key not in columns:
                    columns.append(str(key))

    if not columns:
        return title_prefix + "No data available."

    header_html = "".join(f"<th>{escape(col)}</th>" for col in columns)

    body_rows = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        cells = []
        for col in columns:
            value = row.get(col, "")
            if value is None:
                value = ""
            cells.append(f"<td>{escape(str(value))}</td>")
        body_rows.append(f"<tr>{''.join(cells)}</tr>")

    body_html = "".join(body_rows) if body_rows else "<tr><td colspan=\"1\">No rows returned</td></tr>"
    return title_prefix + f"<table><thead><tr>{header_html}</tr></thead><tbody>{body_html}</tbody></table>"

def _json_to_markdown_table(obj):
    """Convert a list[dict] or dict of simple values to a Markdown table if feasible."""
    try:
        if isinstance(obj, list) and obj and all(isinstance(r, dict) for r in obj):
            # Collect all keys
            keys = []
            for row in obj:
                for k in row.keys():
                    if k not in keys:
                        keys.append(k)
            header = "| " + " | ".join(keys) + " |"
            sep = "| " + " | ".join(["---" for _ in keys]) + " |"
            lines = [header, sep]
            for row in obj:
                vals = [str(row.get(k, "")) for k in keys]
                lines.append("| " + " | ".join(vals) + " |")
            return "\n".join(lines)
        if isinstance(obj, dict):
            # Single-column key/value table
            header = "| Key | Value |"
            sep = "| --- | --- |"
            lines = [header, sep]
            for k, v in obj.items():
                lines.append(f"| {k} | {v} |")
            return "\n".join(lines)
    except Exception:
        pass
    return None

def sanitize_markdown(md: str) -> str:
    """Best-effort markdown normalization: strip illegal chars, ensure code fences balanced, convert JSON to table if raw JSON provided."""
    if md is None:
        return ""
    text = md.strip("\ufeff \n\r")  # remove BOM & outer whitespace
    # If pure JSON, attempt conversion
    if (text.startswith("{") and text.endswith("}")) or (text.startswith("[") and text.endswith("]")):
        try:
            parsed = json.loads(text)
            table = _json_to_markdown_table(parsed)
            if table:
                text = table
        except Exception:
            pass
    # Normalize Windows newlines
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Remove stray nulls
    text = text.replace("\x00", "")
    # Ensure code fences balanced (simple heuristic)
    fence_count = text.count("```")
    if fence_count % 2 == 1:
        text += "\n```"  # close unbalanced fence
    # Collapse >2 blank lines
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text


def _normalize_heading_labels(text: str) -> str:
    lines = text.split("\n")
    normalized_lines = []

    for line in lines:
        stripped = line.strip()
        if not stripped:
            normalized_lines.append("")
            continue

        if stripped.startswith("#") or stripped.startswith("|") or stripped.startswith("```"):
            normalized_lines.append(line)
            continue

        match = re.match(r"^([A-Za-z][A-Za-z0-9 /&()\-]{2,60}):\s*$", stripped)
        if match:
            label = match.group(1).strip().lower()
            if label in HEADING_LABELS:
                normalized_lines.append(f"## {match.group(1).strip()}")
                continue

        normalized_lines.append(line)

    return "\n".join(normalized_lines)


def _normalize_bullets_and_spacing(text: str) -> str:
    lines = text.split("\n")
    formatted = []
    in_code_block = False

    for line in lines:
        stripped = line.strip()

        if stripped.startswith("```"):
            in_code_block = not in_code_block
            formatted.append(line)
            continue

        if in_code_block:
            formatted.append(line)
            continue

        if re.match(r"^\*\*[^\n]+:\*\*(?:\s+.*)?$", line.rstrip()):
            formatted.append(line.rstrip())
            continue

        if stripped in {"-", "*", "•"}:
            continue

        if stripped.startswith("- ") and stripped.endswith(":**") and "**" not in stripped[2:-3]:
            label_text = stripped[2:-3].strip()
            formatted.append(f"**{label_text}:**")
            continue

        if stripped.startswith("- ") and ":**" in stripped and "**" not in stripped.split(":**", 1)[0]:
            label, value = stripped[2:].split(":**", 1)
            label = label.strip()
            value = value.strip()
            formatted.append(f"**{label}:** {value}" if value else f"**{label}:**")
            continue

        if re.match(r"^[•\-*]\S", stripped):
            bullet_text = re.sub(r"^[•\-*]+", "", stripped).strip()
            if not bullet_text:
                continue
            formatted.append(f"- {bullet_text}")
            continue

        formatted.append(line.rstrip())

    text = "\n".join(formatted)

    text = re.sub(r"\n(##?\s[^\n]+)\n(?!\n)", r"\n\1\n\n", text)
    text = re.sub(r"([^\n])\n(##?\s)", r"\1\n\n\2", text)
    text = re.sub(r"\n(\|.+\|)\n(?!(\||```))", r"\n\1\n\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()

def _fix_orphaned_bold(text: str) -> str:
    """
    Fix lines where ** appears only at the end (orphaned bold close)
    e.g.  "- Reason balance cannot be verified**"  →  "- **Reason balance cannot be verified**"
    Also handles "- Some heading**" without a leading **.
    """
    lines = text.split("\n")
    fixed = []
    for line in lines:
        stripped = line.rstrip()
        # Pattern: line ends with ** but has no matching opening **
        # e.g. "- Reason balance cannot be verified**"
        if stripped.endswith("**") and stripped.count("**") == 1:
            # Find the text portion after any leading bullet / whitespace
            m = re.match(r'^(\s*[-*•]\s*)(.*?)(\*\*)$', stripped)
            if m:
                prefix, body, _bold = m.group(1), m.group(2), m.group(3)
                fixed.append(f"{prefix}**{body}**")
                continue
            # No bullet — just a line ending with orphaned **
            m2 = re.match(r'^(\s*)(.*?)(\*\*)$', stripped)
            if m2:
                prefix, body, _bold = m2.group(1), m2.group(2), m2.group(3)
                fixed.append(f"{prefix}**{body}**")
                continue
        fixed.append(line)
    return "\n".join(fixed)


def _wrap_sections_as_collapsible(text: str) -> str:
    """Wrap section content in collapsible <details> tags.

    Structure:
    - ## MRN, ## Region Code, ## Billing Details, ## Eligibility Details → plain headings, NO toggle
    - ## Premium Details  → heading stays, content IS toggled
      - ### sub-headings inside  → nested toggle
        - #### sub-sub-headings  → doubly nested toggle
    - Standalone ### (e.g. Billing Summary) → toggle
    """
    TOGGLE_SECTIONS = {"Premium Details"}

    lines = text.split("\n")
    result = []
    i = 0

    def collect_until(lines, i, stop_prefixes):
        """Collect lines until a line starting with one of stop_prefixes is found."""
        content = []
        while i < len(lines):
            if any(lines[i].strip().startswith(p) for p in stop_prefixes):
                break
            content.append(lines[i])
            i += 1
        while content and not content[-1].strip():
            content.pop()
        return content, i

    def wrap_level4(lines_4):
        """Wrap #### headings and their content into <details> blocks."""
        out = []
        j = 0
        while j < len(lines_4):
            s = lines_4[j].strip()
            if s.startswith("#### "):
                heading = s[5:].strip()
                j += 1
                body, j = collect_until_idx(lines_4, j, ["#### "])
                out += ["", "<details>", f"<summary><strong>{heading}</strong></summary>", ""]
                out += body
                out += ["</details>", ""]
            else:
                out.append(lines_4[j])
                j += 1
        return out

    def wrap_level3(lines_3):
        """Wrap ### headings and their content (including nested ####) into <details> blocks."""
        out = []
        j = 0
        while j < len(lines_3):
            s = lines_3[j].strip()
            if s.startswith("### "):
                heading = s[4:].strip()
                j += 1
                body, j = collect_until_idx(lines_3, j, ["### "])
                nested = wrap_level4(body)
                out += ["", "<details>", f"<summary><strong>{heading}</strong></summary>", ""]
                out += nested
                out += ["</details>", ""]
            else:
                out.append(lines_3[j])
                j += 1
        return out

    def collect_until_idx(lst, start, prefixes):
        content = []
        i = start
        while i < len(lst):
            if any(lst[i].strip().startswith(p) for p in prefixes):
                break
            content.append(lst[i])
            i += 1
        while content and not content[-1].strip():
            content.pop()
        return content, i

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("## "):
            heading_text = stripped[3:].strip()

            if heading_text in TOGGLE_SECTIONS:
                # Collect everything until the next ## heading
                i += 1
                section_lines = []
                while i < len(lines) and not lines[i].strip().startswith("## "):
                    section_lines.append(lines[i])
                    i += 1
                while section_lines and not section_lines[-1].strip():
                    section_lines.pop()

                # Process nested ### and #### inside this section
                inner = wrap_level3(section_lines)

                # Emit: heading IS the toggle summary (arrow appears in front)
                result.append("<details>")
                result.append(f"<summary><h2 style='display:inline'>{heading_text}</h2></summary>")
                result.append("")
                result.extend(inner)
                result.append("</details>")
                result.append("")
            else:
                # Plain heading — pass through unchanged
                result.append(line)
                i += 1

        elif stripped.startswith("### "):
            # Standalone ### outside a TOGGLE_SECTION (e.g. Billing Summary)
            heading_text = stripped[4:].strip()
            i += 1
            body = []
            while i < len(lines) and not lines[i].strip().startswith("## ") and not lines[i].strip().startswith("### "):
                body.append(lines[i])
                i += 1
            while body and not body[-1].strip():
                body.pop()

            nested = wrap_level4(body)
            result += ["", "<details>", f"<summary><strong>{heading_text}</strong></summary>", ""]
            result += nested
            result += ["</details>", ""]

        else:
            result.append(line)
            i += 1

    return "\n".join(result)


def finalize_markdown(content: str) -> str:
    """Sanitize, lightly beautify, wrap sections as collapsible, and append disclaimer once."""
    clean = sanitize_markdown(content)
    clean = _fix_orphaned_bold(clean)
    clean = _normalize_heading_labels(clean)
    clean = _normalize_bullets_and_spacing(clean)
    clean = re.sub(r'(\d{4}-\d{2}-\d{2})T00:00:00', r'\1', clean)
    clean = _wrap_sections_as_collapsible(clean)
    if MARKDOWN_DISCLAIMER.lower() not in clean.lower():
        clean += f"\n\n{MARKDOWN_DISCLAIMER}"
    return clean

def parse_member_coverage_details(members_detail_str: str) -> dict:
    if not members_detail_str:
        return {"subscriber": None, "dependents": []}

    subscriber = None
    dependents = []

    for part in members_detail_str.split(" | "):
        part = part.strip()
        if not part or ":" not in part:
            continue

        tokens = [t.strip() for t in part.split(":", 5)]
        role = tokens[0] if len(tokens) > 0 else ""
        mrn = tokens[1] if len(tokens) > 1 else ""
        name = tokens[2] if len(tokens) > 2 else ""
        coverage_start_date = tokens[3] if len(tokens) > 3 and tokens[3] else "N/A"
        coverage_end_date = tokens[4] if len(tokens) > 4 and tokens[4] else "N/A"
        person_covered = tokens[5] if len(tokens) > 5 and tokens[5] else "N/A"

        member_info = {
            "role": role,
            "name": name,
            "mrn": mrn,
            "coverage_start_date": coverage_start_date,
            "coverage_end_date": coverage_end_date,
            "person_covered": person_covered,
        }

        if role.lower() in ("self", "subscriber"):
            subscriber = member_info
        else:
            dependents.append(member_info)

    return {"subscriber": subscriber, "dependents": dependents}


def format_members(members_str: str) -> list[str]:
    if not members_str:
        return []
    subscriber: dict[str, str] | None = None
    dependents: list[dict[str, str]] = []

    for part in members_str.split(" | "):
        part = part.strip()
        if not part or ":" not in part:
            continue
        tokens = [t.strip() for t in part.split(":", 2)]
        role, mrn = tokens[0], tokens[1]
        name = tokens[2] if len(tokens) > 2 else ""
        if role.lower() in ("self", "subscriber"):
            subscriber = {"name": name, "mrn": mrn}
        else:
            dependents.append({"role": role, "name": name, "mrn": mrn})

    lines: list[str] = []
    if subscriber:
        lines.append("**Subscriber:**")
        if subscriber["name"]:
            lines.append(f"- Name: {subscriber['name']}")
        lines.append(f"- MRN: {subscriber['mrn']}")

    if dependents:
        if lines:
            lines.append("")
        lines.append("**Dependents:**")
        for dep in dependents:
            lines.append(f"- {dep['role']}:")
            if dep["name"]:
                lines.append(f"  - Name: {dep['name']}")
            lines.append(f"  - MRN: {dep['mrn']}")

    return lines


def parse_members(members_str: str) -> dict:
    if not members_str:
        return {"subscriber": None, "dependents": []}

    subscriber = None
    dependents = []

    for part in members_str.split(" | "):
        part = part.strip()
        if not part or ":" not in part:
            continue
        tokens = [t.strip() for t in part.split(":", 2)]
        role, mrn = tokens[0], tokens[1]
        name = tokens[2] if len(tokens) > 2 else ""
        member_info = {"role": role, "name": name, "mrn": mrn}
        if role.lower() in ("self", "subscriber"):
            subscriber = member_info
        else:
            dependents.append(member_info)

    return {"subscriber": subscriber, "dependents": dependents}

def strip_member_info(text: str) -> str:
    """
    Remove subscriber/dependent names, MRNs, and relationship info before persisting.
    Covers:
      - Markdown bullet lines with Name/MRN labels
      - Markdown pipe-table rows from the Subscriber and Dependents tables
      - Table header and separator rows for those tables
    """
    if not text:
        return text

    # Bullet-style patterns (- **Label:** value)
    bullet_patterns = [
        r"^\s*Subscriber:.*",
        r"^\s*Dependents:.*",
        r"^\s*•\s*Dependents:.*",
        r"^\s*[•]\s*.*:.*",
        r"^\s*(Name|MRN):.*",
        r"^\s*[•]\s*(Name|MRN):.*",
        r"^\s*•\s*\*\*Coverage Members\*\*:.*",
        r"^\s*[-*]\s*\*\*Subscriber Name:\*\*.*",
        r"^\s*[-*]\s*\*\*Subscriber MRN:\*\*.*",
        r"^\s*[-*]\s*\*\*[A-Za-z /_-]+ Name:\*\*.*",
        r"^\s*[-*]\s*\*\*[A-Za-z /_-]+ MRN:\*\*.*",
        r"^\s*\*\*Subscriber Name:\*\*.*",
        r"^\s*\*\*Subscriber MRN:\*\*.*",
        r"^\s*\*\*[A-Za-z /_-]+ Name:\*\*.*",
        r"^\s*\*\*[A-Za-z /_-]+ MRN:\*\*.*",
    ]

    # Pipe-table header rows that identify a subscriber or dependent table
    table_header_patterns = [
        # Subscriber table header: | Name | MRN | Coverage Start Date | Coverage End Date |
        r"^\s*\|\s*Name\s*\|\s*MRN\s*\|.*",
        # Dependents table header: | Relationship | Name | MRN | ... |
        r"^\s*\|\s*Relationship\s*\|\s*Name\s*\|\s*MRN\s*\|.*",
        # Table separator rows (| --- | --- | ...)
        r"^\s*\|[\s\-|]+\|\s*$",
        # Any pipe-table data row — matches | cell | cell | ... |
        # Catches both subscriber row (| FullName | MAS... | date | date |)
        # and dependent rows (| Spouse | FullName | MAS... | date | date |)
        r"^\s*\|[^|]+\|[^|]+\|.*\|\s*$",
    ]

    # Section heading rows that introduce the tables (strip the heading itself too)
    heading_patterns = [
        r"^\s*#{1,6}\s*Subscriber\s*$",
        r"^\s*#{1,6}\s*Dependents\s*$",
    ]

    all_patterns = bullet_patterns + table_header_patterns + heading_patterns

    cleaned = []
    for line in text.splitlines():
        stripped = line.strip()
        if any(re.match(p, stripped, re.IGNORECASE) for p in all_patterns):
            continue
        cleaned.append(line)
    return "\n".join(cleaned)




# Fields that contain PII or internal keys that should never be persisted to blob
_PII_KEYS = {
    "MEMBER_MRN",
    "MEMBER_MRN_PFX",
    "FIRST_NAME",
    "LAST_NAME",
    "FK_CNOP_CNT_OPT_IK",
}

def strip_pii_keys(obj):
    """
    Recursively remove PII fields from a dict, list of dicts, or JSON string.
    Returns the same type as the input (dict → dict, list → list, str → str).
    """
    if isinstance(obj, str):
        try:
            parsed = json.loads(obj)
            return json.dumps(strip_pii_keys(parsed))
        except (json.JSONDecodeError, TypeError):
            return obj
    if isinstance(obj, list):
        return [strip_pii_keys(item) for item in obj]
    if isinstance(obj, dict):
        return {k: strip_pii_keys(v) for k, v in obj.items() if k not in _PII_KEYS}
    return obj


def safe_str(val) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    return str(val).strip()

def safe_float(val) -> float:
    try:
        return float(val or 0)
    except (TypeError, ValueError):
        return 0.0

def safe_list(val):
    return val if isinstance(val, list) else []

# Add this at the top of functions that do heavy date parsing
def create_date_cache():
    """Create a cache dictionary for parsed dates to avoid repeated parsing."""
    return {}

def get_cached_date(date_str, cache):
    """Get cached parsed date or parse and cache it."""
    if not date_str or not isinstance(date_str, str):
        return None
    
    if date_str not in cache:
        try:
            cache[date_str] = parse_datetime_flexible(date_str)
        except ValueError:
            cache[date_str] = None
    
    return cache[date_str]


def parse_datetime_flexible(date_str):
    """
    Parse datetime string in multiple formats, including nanosecond precision.
    
    Supported formats:
    - ISO 8601: 2025-06-24T15:50:52.279193000Z
    - Standard: 2025-06-24 15:50:52.279193000
    - With microseconds: 2025-06-24T15:50:52.279193Z
    - Date only: 2025-06-24
    """
    if not date_str or not isinstance(date_str, str):
        return None
    
    date_str = date_str.strip()
    
    if not date_str:
        return None
    
    # List of format patterns to try
    formats = [
        # ISO 8601 with nanoseconds
        "%Y-%m-%dT%H:%M:%S.%f",  # Will handle up to 6 digits, truncates rest
        # Standard format with space and nanoseconds
        "%Y-%m-%d %H:%M:%S.%f",
        # ISO 8601 without microseconds
        "%Y-%m-%dT%H:%M:%S",
        # Standard format without microseconds
        "%Y-%m-%d %H:%M:%S",
        # Date only
        "%Y-%m-%d",
        # ISO 8601 with Z timezone indicator
        "%Y-%m-%dT%H:%M:%SZ",
    ]
    
    # Remove timezone indicator if present
    if date_str.endswith('Z'):
        date_str = date_str[:-1]
    
    # Handle nanosecond precision by truncating to microseconds
    # Format: 2025-06-24 15:50:52.279193000 has 9 digits after decimal
    # Python's %f only handles 6 digits (microseconds)
    if '.' in date_str:
        parts = date_str.split('.')
        # Take only first 6 digits after decimal point
        microseconds = parts[1][:6]
        date_str = f"{parts[0]}.{microseconds}"
    
    for fmt in formats:
        try:
            parsed_date = datetime.strptime(date_str, fmt)
            return parsed_date
        except ValueError:
            continue
    # raise ValueError(f"Date string '{date_str}' is not in a recognized format. Supported formats: ISO 8601, standard datetime, date only")
    return None

def set_from_date(to_date_str):
    """
    Takes a toDate string in 'YYYY-MM-DD' format and returns a fromDate
    that is exactly 3 years before, set to the 1st of that month.
    
    Examples:
    - to_date: 2024-06-15 → from_date: 2021-06-01
    - to_date: 2024-02-28 → from_date: 2021-02-01
    - to_date: 2025-01-10 → from_date: 2022-01-01
    """
    if not to_date_str:
        return ""

    try:
        to_date = datetime.strptime(to_date_str, "%Y-%m-%d")
        # Subtract 3 years
        from_date = to_date - relativedelta(years=3)
        # Set day to 1st of the month
        from_date = from_date.replace(day=1)
        return from_date.strftime("%Y-%m-%d")
    except ValueError:
        return ""
        

def format_date_to_yyyy_mm_dd(date_str):
    """
    Convert various date formats to YYYY-MM-DD format.
    
    Supports:
    - 2024-02-09 00:00:00 (with time)
    - 2024-02-09T00:00 (ISO format)
    - 2024-02-09 (already correct)
    """
    if not date_str or not isinstance(date_str, str):
        return None
    
    try:
        parsed_date = parse_datetime_flexible(date_str)
        return parsed_date.strftime("%Y-%m-%d")
    except (ValueError, AttributeError) as e:
        return None
    

def _stringify_table_rows(rows, headers):
    normalized_rows = []
    column_count = len(headers)

    for row in rows or []:
        row_values = list(row) if isinstance(row, (list, tuple)) else [row]
        row_values = row_values[:column_count] + [""] * max(0, column_count - len(row_values))
        normalized_rows.append(["" if cell is None else str(cell) for cell in row_values])

    return normalized_rows


def _is_numeric_like(value: str) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    if not text:
        return False

    text = text.replace(",", "")
    if text.startswith("$"):
        text = text[1:]
    if text.startswith("(") and text.endswith(")"):
        text = f"-{text[1:-1]}"

    return bool(re.fullmatch(r"-?\d+(?:\.\d+)?", text))


def _is_date_like(value: str) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    if not text:
        return False
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", text))


def format_table(rows, headers):
    """Markdown table formatter optimized for consistent renderer-friendly output."""
    headers = [str(header) if header is not None else "" for header in headers]
    normalized_rows = _stringify_table_rows(rows, headers)

    header_line = "| " + " | ".join(headers) + " |"
    separator_line = "| " + " | ".join(["---" for _ in headers]) + " |"

    row_lines = [
        "| " + " | ".join(row[idx] if idx < len(row) else "" for idx in range(len(headers))) + " |"
        for row in normalized_rows
    ]

    return "\n".join([header_line, separator_line] + row_lines)



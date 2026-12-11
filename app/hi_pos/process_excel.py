import openpyxl
import pandas as pd
import math
import json
from typing import List, Tuple, Dict, Any, Union
from io import BytesIO
from typing import Optional
from pathlib import Path



def detect_header_row(file_content: BytesIO, sheet_name: str, max_preview_rows: int = 20) -> int:
    file_content.seek(0)
    preview = pd.read_excel(file_content, sheet_name=sheet_name, header=None, nrows=max_preview_rows)
    print("🧩 Detected Columns:", preview.columns.tolist())

    best_score = -1
    best_row = 0

    for idx, row in preview.iterrows():
        non_null_count = row.count()
        total_cols = len(row)

        # Basic threshold
        if non_null_count < total_cols / 2:
            continue

        # Heuristic: header rows usually have mostly strings
        string_count = sum(isinstance(x, str) for x in row)

        # Heuristic: headers usually have no duplicates
        unique_count = len(set(str(x).strip().lower() for x in row if pd.notna(x)))

        score = string_count + unique_count

        if score > best_score:
            best_score = score
            best_row = idx
    

    return best_row


def load_sheet_with_dynamic_header(file_content: BytesIO, sheet_name: str) -> pd.DataFrame:
    # Important: rewind buffer before reading
    file_content.seek(0)
    header_row = detect_header_row(file_content, sheet_name)
    file_content.seek(0)
    df = pd.read_excel(file_content, sheet_name=sheet_name, header=header_row)
    df.reset_index(drop=True, inplace=True)
    return df, header_row



def find_table_regions(sheet, min_cols=3, min_rows=3):
    """Detect bounding boxes of tables (dense regions)"""
    max_row = sheet.max_row
    max_col = sheet.max_column
    visited = [[False] * (max_col + 1) for _ in range(max_row + 1)]
    tables = []

    for r in range(1, max_row + 1):
        for c in range(1, max_col + 1):
            if visited[r][c]:
                continue
            cell = sheet.cell(row=r, column=c)
            if cell.value not in (None, ''):
                # Try to grow a box around this starting cell
                end_r, end_c = r, c
                while end_r + 1 <= max_row and any(sheet.cell(row=end_r + 1, column=x).value not in (None, '') for x in range(c, c + min_cols)):
                    end_r += 1
                while end_c + 1 <= max_col and any(sheet.cell(row=x, column=end_c + 1).value not in (None, '') for x in range(r, r + min_rows)):
                    end_c += 1

                width = end_c - c + 1
                height = end_r - r + 1

                if width >= min_cols and height >= min_rows:
                    # Mark visited and save table region
                    for rr in range(r, end_r + 1):
                        for cc in range(c, end_c + 1):
                            visited[rr][cc] = True
                    tables.append(((r, c), (end_r, end_c)))
    return tables

def is_inside_table(cell_row, cell_col, table_regions):
    """Check if a cell falls inside any detected table region"""
    for (start_r, start_c), (end_r, end_c) in table_regions:
        if start_r <= cell_row <= end_r and start_c <= cell_col <= end_c:
            return True
    return False

def extract_non_tabular_text_from_excel(file_path):
    workbook = openpyxl.load_workbook(file_path, data_only=True)
    text_data = {}

    for sheet_name in workbook.sheetnames:
        sheet = workbook[sheet_name]
        table_regions = find_table_regions(sheet)
        extracted_texts = []

        for row in sheet.iter_rows():
            for cell in row:
                if cell.value and isinstance(cell.value, str):
                    if not is_inside_table(cell.row, cell.column, table_regions):
                        extracted_texts.append(cell.value.strip())

        cleaned_texts = list(dict.fromkeys(extracted_texts))
        text_data[sheet_name] = "\n".join(cleaned_texts)

    return text_data

def is_gray_color(fill) -> bool:
    if not fill or fill.fill_type != 'solid':
        return False

    color = fill.start_color

    # Handle RGB colors directly 
    if hasattr(color, 'rgb') and isinstance(color.rgb, str):
        rgb = color.rgb.upper()
        known_gray_hex = {
            "FF808080",  # Standard gray
            "FFBFBFBF",  # Light gray
            "FFD9D9D9",  # Very light gray
            "FF696969",  # Dark gray
            "FFDCDCDC",  # Gainsboro
            "FFE5E5E5",  # Near-white gray
        }
        if rgb in known_gray_hex:
            return True

    # Handle Theme colors 
    if hasattr(color, 'theme') and isinstance(color.theme, int):
        theme = color.theme
        tint = getattr(color, 'tint', 0.0)  # Tint value - light/darkness

        # Check for Theme 0 (grayish)
        if theme == 0:
            if -0.4 < tint < 0.4:  
                return True

    
    if hasattr(color, 'theme') and isinstance(color.theme, int):
        theme = color.theme
        if theme in {1, 2, 3}:  # Additional theme colors that might look gray
            return True

    return False

def is_subheading_row(sheet, row_num: int, merged_ranges) -> bool:
    cell_a = sheet.cell(row=row_num, column=1)
    is_merged = any(
        r.min_row == row_num and r.min_col == 1 and r.max_col == 2
        for r in merged_ranges
    )
    is_bold = cell_a.font and cell_a.font.bold
    is_gray = is_gray_color(cell_a.fill)
    return is_merged and is_bold and is_gray

def is_subheading_row_within_table(sheet, row_num: int, start_col: int, end_col: int) -> bool:
        cells = [sheet.cell(row=row_num, column=col) for col in range(start_col, end_col + 1)]
        bold_count = sum(1 for cell in cells if cell.font and cell.font.bold)
        text_values = [cell.value for cell in cells if cell.value and isinstance(cell.value, str)]
        if not text_values:
            return False
        unique_texts = set(t.strip().lower() for t in text_values)
        is_uniform = len(unique_texts) == 1
        return bold_count >= (end_col - start_col + 1) * 0.6 and is_uniform


def find_subheadings(sheet, table_header_row: Optional[int] = None, columns=[1, 2]) -> Union[List[Tuple[int, str]], str]:
    merged_ranges = list(sheet.merged_cells.ranges)
    subheadings = []

    for row in range(1, sheet.max_row + 1):
        if table_header_row is not None and row == table_header_row:
            # Skip the header row of the table
            continue

        # Find merged ranges that cover this row and any of the columns
        merged_cells_in_row = [
            r for r in merged_ranges 
            if r.min_row == row and any(c in columns for c in range(r.min_col, r.max_col + 1))
        ]

        # Check merged cells first
        found_subheading = False
        for merged_range in merged_cells_in_row:
            cell = sheet.cell(row=merged_range.min_row, column=merged_range.min_col)
            if cell.value and isinstance(cell.value, str) and cell.font and cell.font.bold:
                subheadings.append((row, cell.value.strip()))
                found_subheading = True
                break  # stop after first bold merged subheading found

        if found_subheading:
            continue  # next row

        # If no merged bold subheading found, check single cells in the columns
        for col in columns:
            cell = sheet.cell(row=row, column=col)
            if cell.value and isinstance(cell.value, str) and cell.font and cell.font.bold:
                subheadings.append((row, cell.value.strip()))
                found_subheading = True
                break

        # If none found, just continue to next row

    return subheadings if subheadings else "none"



def is_inner_subheading_row(sheet, row_idx: int, merged_ranges) -> bool:
    cell = sheet.cell(row=row_idx, column=5)  # Column E
    is_bold = cell.font and cell.font.bold
    is_colored = is_gray_color(cell.fill)
    has_text = cell.value is not None and str(cell.value).strip() != ""
    return has_text and (is_bold or is_colored)



def find_inner_subheadings(sheet, top_subheading_rows: List[int]) -> List[Tuple[int, str]]:
    merged_ranges = list(sheet.merged_cells.ranges)
    inner_subheadings = []

    top_subheading_rows = sorted(top_subheading_rows + [sheet.max_row + 1])

    for i in range(len(top_subheading_rows) - 1):
        start = top_subheading_rows[i] + 1
        end = top_subheading_rows[i + 1]
        for row_idx in range(start, end):
            if is_inner_subheading_row(sheet, row_idx, merged_ranges):
                val = sheet.cell(row=row_idx, column=5).value
                if val:
                    inner_subheadings.append((row_idx, str(val).strip()))

    return inner_subheadings



def unmerge_and_forward_fill(sheet):
    merged_ranges = list(sheet.merged_cells.ranges)
    for merged_range in merged_ranges:
        min_col, min_row, max_col, max_row = merged_range.bounds
        value = sheet.cell(row=min_row, column=min_col).value
        sheet.unmerge_cells(merged_range.coord)
        for row in range(min_row, max_row + 1):
            for col in range(min_col, max_col + 1):
                sheet.cell(row=row, column=col).value = value


def sanitize_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    return df.map(
        lambda x: None if isinstance(x, float) and (math.isnan(x) or math.isinf(x)) else x
    )

def remove_unicode_whitespace(obj):
    if isinstance(obj, str):
        return obj.replace('\u00a0', ' ').strip()
    elif isinstance(obj, list):
        return [remove_unicode_whitespace(i) for i in obj]
    elif isinstance(obj, dict):
        return {remove_unicode_whitespace(k): remove_unicode_whitespace(v) for k, v in obj.items()}
    else:
        return obj

def group_rows_by_nested_subheadings(
    df: pd.DataFrame,
    top_subheading_rows: List[Tuple[int, str]],
    inner_subheading_rows: List[Tuple[int, str]]
) -> List[Dict[str, Any]]:
    result = []

    top_indices = [r for r, _ in top_subheading_rows]
    top_texts = {r: t for r, t in top_subheading_rows}
    inner_indices = [r for r, _ in inner_subheading_rows]
    inner_texts = {r: t for r, t in inner_subheading_rows}

    current_top = None
    current_inner = None
    top_group = []
    inner_group = []
    fallback_rows = []

    no_subheading_rows = []

    for i, row in df.iterrows():
        excel_row = i + 2  # Adjust for Excel 1-based index if needed

        # New top-level heading
        if excel_row in top_indices:
            # Finalize inner group
            if current_inner and inner_group:
                top_group.append({
                    "subheading": current_inner,
                    "rows": inner_group
                })
                current_inner = None
                inner_group = []

            # Finalize previous top-level section
            if current_top is not None:
                result.append({
                    "subheading": current_top,
                    "rows": fallback_rows,
                    "children": top_group
                })

            current_top = top_texts[excel_row]
            fallback_rows = []
            top_group = []

        # New inner subheading
        elif excel_row in inner_indices:
            # Finalize previous inner section
            if current_inner and inner_group:
                top_group.append({
                    "subheading": current_inner,
                    "rows": inner_group
                })

            current_inner = inner_texts[excel_row]
            inner_group = []

        # Content row
        else:
            if current_inner:
                inner_group.append(row.to_dict())
            elif current_top:
                fallback_rows.append(row.to_dict())
            else:
                no_subheading_rows.append(row.to_dict())

    # Finalize last inner group
    if current_inner and inner_group:
        top_group.append({
            "subheading": current_inner,
            "rows": inner_group
        })

    # Finalize last top-level group
    if current_top:
        result.append({
            "subheading": current_top,
            "rows": fallback_rows,
            "children": top_group
        })

    # Add no-subheading rows as separate group if any
    if no_subheading_rows:
        result.insert(0, {
            "subheading": None,
            "rows": no_subheading_rows,
            "children": []
        })

    return result

def detect_header_row(file_content: BytesIO, sheet_name: str, max_preview_rows: int = 20) -> int:
    file_content.seek(0)
    preview = pd.read_excel(file_content, sheet_name=sheet_name, header=None, nrows=max_preview_rows)
    for idx, row in preview.iterrows():
        non_null_count = row.count()
        total_cols = len(row)
        if non_null_count >= total_cols / 2:
            return idx
    return 0  # fallback

def process_excel_file_to_grouped_json(file_stream: BytesIO) -> Dict[str, Any]:
    file_stream.seek(0)
    workbook = openpyxl.load_workbook(file_stream, data_only=True)

    result = {}

    for sheet_name in workbook.sheetnames:
        sheet = workbook[sheet_name]

        # 🚫 Skip hidden sheets
        if sheet.sheet_state != "visible":
            print(f"⚠️ Skipping hidden sheet: {sheet_name}")
            continue

        print(f"\n📝 Processing Sheet: {sheet_name}")

        # Step 1: Unmerge and forward fill to preserve layout
        unmerge_and_forward_fill(sheet)

        # Step 2: Detect table region
        table_regions = find_table_regions(sheet)
        if not table_regions:
            print(f"⚠️ No tables detected in '{sheet_name}' — skipping")
            continue

        (start_r, start_c), _ = table_regions[0]

        # Step 3: Extract plain text above the first table
        plain_texts = []
        for r in range(1, start_r):
            row_values = [cell.value for cell in sheet[r] if cell.value and isinstance(cell.value, str)]
            print("\nPLAIN TEXT ROWS: ", row_values)
            if row_values:
                plain_texts.append(" ".join(str(v).strip() for v in row_values))
        plain_text_block = "\n".join(plain_texts).strip()

        # Step 4: Save modified workbook to buffer
        modified_file = BytesIO()
        workbook.save(modified_file)
        modified_file.seek(0)

        df = pd.read_excel(modified_file, sheet_name=sheet_name, header=start_r-1)
        df.insert(0, "rowNum", range(start_r + 1, start_r + 1 + len(df)))
        df = df.fillna("none")

        # Step 7: Subheading detection
        top_subheading_rows = find_subheadings(sheet, table_header_row=start_r)
        if top_subheading_rows == "none":
            grouped = [{
                "subheading": None,
                "rows": df.to_dict(orient="records"),
                "children": []
            }]
        else:
            top_indices = [r for r, _ in top_subheading_rows]
            inner_subheading_rows = find_inner_subheadings(sheet, top_indices)
            grouped = group_rows_by_nested_subheadings(df, top_subheading_rows, inner_subheading_rows)

        # Step 8: Prepend plain text if available
        if plain_text_block:
            result[sheet_name] = [{
                "subheading": "Plain text",
                "rows": [{"text": plain_text_block}],
                "children": []
            }] + grouped
        else:
            result[sheet_name] = grouped

    return result


def flatten_grouped_json_for_index(grouped_data: Dict[str, List[Dict]]) -> List[Dict]:
    flat_doc = []

    for sheet_name, sections in grouped_data.items():
        for section in sections:
            top_level_heading = section.get("subheading") or ""
            direct_rows = section.get("rows") or []
            children = section.get("children") or []

            # Rows directly under top-level heading, no inner subheading
            for row in direct_rows:
                flat_doc.append({
                    "sheet": sheet_name,
                    "heading": top_level_heading,
                    "parent_heading": "",
                    "content": row
                })

            # Rows under inner subheadings (children)
            for child_section in children:
                # print("Print child found")
                inner_heading = child_section.get("subheading") or ""
                for row in child_section.get("rows", []):
                    flat_doc.append({
                        "sheet": sheet_name,
                        "heading": inner_heading,
                        "parent_heading": top_level_heading,
                        "content": row
                    })

    return flat_doc



def add_document_name_smartnoteid_to_json(json_data, document_name, smartnote_id):

    for item in json_data:
        item["document"] = document_name
        item["smartnote_id"] = smartnote_id
    return json_data



def process_excel(file, document_name, smartnote_id):
    excel_json = process_excel_file_to_grouped_json(file)
    flat_json = flatten_grouped_json_for_index(excel_json)
    flat_json = add_document_name_smartnoteid_to_json(flat_json, document_name, smartnote_id)
    flat_json = remove_unicode_whitespace(flat_json)
    return flat_json

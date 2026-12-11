import re
from io import BytesIO
import pandas as pd
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

_STEP_PREFIX = re.compile(r'^Step\s*\d+:', re.IGNORECASE)
_UNESCAPED_PIPE = re.compile(r'(?<!\\)\|')


def _realign_overflow_row(cells: list, header: list) -> list:
    """Merge cells split by a stray '|' back into Step Description or Expected Result."""
    ncols = len(header)
    extra = len(cells) - ncols
    names = [h.strip().lower() for h in header]
    step_idx = next((i for i, n in enumerate(names) if n in ('step description', 'detailed step description')), None)
    exp_idx = names.index('expected result') if 'expected result' in names else None

    if step_idx is not None and exp_idx == step_idx + 1:
        expected_start = next(
            (
                idx
                for idx in range(step_idx + 1, len(cells))
                if _STEP_PREFIX.match(cells[idx])
            ),
            None,
        )
        trailing_column_count = ncols - exp_idx - 1
        trailing_start = len(cells) - trailing_column_count

        if expected_start is not None and expected_start < trailing_start:
            step_description = ' | '.join(cells[step_idx:expected_start])
            expected_result = ' | '.join(cells[expected_start:trailing_start])
            return (
                cells[:step_idx]
                + [step_description, expected_result]
                + cells[trailing_start:]
            )

    return cells[: ncols - 1] + [' | '.join(cells[ncols - 1:])]


def markdown_to_excel(markdown_table: str, sheet_name: str) -> BytesIO:
    import json, traceback

    # normalize common tokens
    md = markdown_table.replace(r'\\n', '<br>').replace('\\n', '<br>').replace('\r\n', '\n')

    lines = [line.rstrip() for line in md.splitlines() if line.strip()]

    # remove separator line if present
    if len(lines) > 1 and all(c in '-|: ' for c in lines[1]):
        lines.pop(1)

    rows = []
    for li, line in enumerate(lines):
        # make sure row has leading/trailing pipe so split logic is stable
        if not line.startswith('|'):
            line = '|' + line
        if not line.endswith('|'):
            line = line + '|'
        parts = _UNESCAPED_PIPE.split(line)
        # interior cells
        cells = [cell.strip().replace('\\|', '|') for cell in parts[1:-1]]
        rows.append(cells)

    if not rows:
        raise ValueError("Empty markdown table")

    header = rows[0]
    ncols = len(header)

    normalized_rows = []
    debug_rows = []
    for idx, r in enumerate(rows):
        if len(r) == ncols:
            normalized_rows.append(r)
            continue
        debug_rows.append({"idx": idx, "len": len(r), "row": r if idx < 20 else "<omitted>"})
        if len(r) < ncols:
            # pad short rows
            r = r + [""] * (ncols - len(r))
            normalized_rows.append(r)
            continue
        normalized_rows.append(_realign_overflow_row(r, header))

    # Save a debug file if any mismatches found (helps reproduce server 500)
    if debug_rows:
        try:
            with open("debug_markdown_rows.json", "w", encoding="utf-8") as fh:
                json.dump({"header_len": ncols, "mismatches": debug_rows[:100]}, fh, ensure_ascii=False, indent=2)
        except Exception:
            traceback.print_exc()

    try:
        df = pd.DataFrame(normalized_rows[1:], columns=normalized_rows[0])
    except Exception:
        # write debug payload and re-raise with helpful context
        with open("debug_markdown_payload.txt", "w", encoding="utf-8") as fh:
            fh.write(md[:200000])
        raise RuntimeError("Failed building DataFrame from markdown table. See debug_markdown_payload.txt and debug_markdown_rows.json")

    # handle <br> splitting expansion
    step_col = "Step Description"
    expected_col = "Expected Result"
    if "Detailed Step Description" in df.columns and step_col not in df.columns:
        df = df.rename(columns={"Detailed Step Description": step_col})

    def _split_steps_cell(text: str):
        """Split a cell into step fragments using <br> or newline, and handle comma-joined 'Step N:' sequences."""
        if text is None:
            return [""]
        t = str(text).strip()
        if not t:
            return [""]
        # normalize explicit markers to newline
        t = t.replace('<br>', '\n')
        parts = [p.strip() for p in t.splitlines() if p.strip()]
        out = []
        for p in parts:
            if re.search(r'Step\s*\d+:', p) and ',Step' in p:
                sub = re.split(r',\s*(?=Step\s*\d+:)', p)
                out.extend([s.strip() for s in sub if s.strip()])
            else:
                out.append(p)
        return out or [""]

    expanded_rows = []
    for _, row in df.iterrows():
        steps_list = _split_steps_cell(row.get(step_col, "")) if step_col in df.columns else [""]
        expected_list = _split_steps_cell(row.get(expected_col, "")) if expected_col in df.columns else [""]

        max_len = max(len(steps_list), len(expected_list))
        steps_list += [""] * (max_len - len(steps_list))
        expected_list += [""] * (max_len - len(expected_list))

        for i, (s, e) in enumerate(zip(steps_list, expected_list)):
            new_row = row.copy()
            if step_col in df.columns:
                new_row[step_col] = s
            if expected_col in df.columns:
                new_row[expected_col] = e
            # clear static columns for continuation rows so only step/expected stay populated
            if i > 0:
                for col in df.columns:
                    if col not in [step_col, expected_col]:
                        new_row[col] = ""
            expanded_rows.append(new_row)

    df = pd.DataFrame(expanded_rows, columns=df.columns)

    # normalize any remaining <br> tokens into real newlines
    df = df.replace({r'<br>': '\n'}, regex=True)

    # ...existing code to write excel follows...
    output = BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name=sheet_name)

        worksheet = writer.sheets[sheet_name]
        for row in worksheet.iter_rows():
            for cell in row:
                cell.alignment = Alignment(wrap_text=True, vertical='top')

        for column in worksheet.columns:
            max_length = 0
            column_letter = get_column_letter(column[0].column)
            for cell in column:
                try:
                    if cell.value:
                        lines_in_cell = str(cell.value).split('\n')
                        cell_length = max(len(line) for line in lines_in_cell)
                        max_length = max(max_length, cell_length)
                except:
                    pass
            adjusted_width = min(max(max_length + 2, 10), 60)
            worksheet.column_dimensions[column_letter].width = adjusted_width

    output.seek(0)
    return output
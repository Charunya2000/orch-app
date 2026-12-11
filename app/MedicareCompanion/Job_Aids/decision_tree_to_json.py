"""
Build an AI-readable MA OEP Decision Tree graph from the two job-aid CSVs.

Inputs (the two exported "Book 1" sheets):
  * Nodes sheet:    node_id, node_type, label, question, notes
  * Branches sheet: branch_id, from_node, condition, to_node

Output is a single JSON graph that a model can traverse, starting at the root
node, answering each decision's Yes/No question using member data, and following
the matching branch until it lands on an outcome node. Each outcome tells the
model whether the member is eligible for MA OEP and, via the node notes, why.

Design goals:
  * Every possible path is walkable: each decision node lists its Yes/No edges
    with the exact next node_id and a copy of the destination's summary so a
    model can reason one hop ahead without re-scanning.
  * Node types are derived, not trusted: a node with outgoing branches is a
    "decision"; a node with none is an "outcome". (The source sheet only tags
    node 1..12 sporadically.)
  * Outcomes are classified as "eligible" / "not_eligible" from their label so
    downstream code can branch on a stable field instead of prose.
  * External data hook: node(s) whose question references the MA Contract
    Directory are annotated so the same model can later read
    MA_Contract_Directory.json, look up the member's current contract number,
    and resolve the Yes/No (green = Yes, red or not-listed = No).

Usage:
    python decision_tree_to_json.py \
        --nodes "Book 1(MA OEP  Decision Tree Nodes).csv" \
        --branches "Book 1(MA OEP  Decision Tree Branches).csv" \
        -o MA_OEP_Decision_Tree.json

If run with no arguments from the Job Aids folder, it auto-discovers the two
"Book 1(...Decision Tree...)" CSVs and writes MA_OEP_Decision_Tree.json.
"""

import argparse
import csv
import glob
import io
import json
import os
import re
import sys

_WS_RE = re.compile(r"\s+")

# Some job-aid CSVs have been re-saved in a way that destroyed non-ASCII bytes,
# leaving the Unicode replacement char U+FFFD where an en-dash or apostrophe was.
# Repair the two unambiguous cases by context: between word chars it was an
# apostrophe (member's), otherwise a spaced en-dash (Jan 1 – Mar 31).
_FFFD_APOS_RE = re.compile(r"(?<=\w)\ufffd(?=\w)")
_FFFD_DASH_RE = re.compile(r"\s*\ufffd\s*")


def _repair_replacement_char(value: str) -> str:
    value = _FFFD_APOS_RE.sub("\u2019", value)
    value = _FFFD_DASH_RE.sub(" \u2013 ", value)
    return value


def _clean(value: str) -> str:
    """Repair replacement chars, collapse internal whitespace/newlines, trim."""
    if value is None:
        return ""
    return _WS_RE.sub(" ", _repair_replacement_char(value)).strip()


def _read_text(path: str, encoding: str | None = None) -> str:
    """Read a CSV file, tolerating common Windows encodings (utf-8-sig, cp1252)."""
    encodings = [encoding] if encoding else ["utf-8-sig", "cp1252"]
    last_err = None
    for enc in encodings:
        try:
            with open(path, "r", encoding=enc, newline="") as fh:
                return fh.read()
        except UnicodeDecodeError as e:
            last_err = e
    raise last_err


def _read_records(path: str, encoding: str | None = None) -> list[dict]:
    """Parse a CSV file into a list of dicts keyed by the header row (cleaned)."""
    text = _read_text(path, encoding)
    # Use a StringIO so the csv module sees the real newlines inside quoted
    # multi-line cells. Splitting on lines first would strip those newlines and
    # cause wrapped words to be concatenated (e.g. "eligible" + "for").
    reader = csv.DictReader(io.StringIO(text))
    records = []
    for row in reader:
        record = {}
        for key, val in row.items():
            if key is None:
                continue
            header = key.strip() if key else key
            record[header] = _clean(val)
        records.append(record)
    return records


def _classify_outcome(label: str) -> str:
    """Map an outcome node's label to a stable eligibility flag."""
    low = label.lower()
    if "not eligible" in low or "is not eligible" in low:
        return "not_eligible"
    if "eligible" in low:
        return "eligible"
    return "unknown"


def _contract_directory_hint(question: str, notes: str) -> dict | None:
    """Flag decision nodes that must be answered via the MA Contract Directory."""
    text = f"{question} {notes}".lower()
    if "contract directory" in text or (
        "highlighted in green" in text or "highlighted in red" in text
    ):
        return {
            "source": "MA_Contract_Directory.json",
            "member_field": "current_contract_number",
            "directory_field": "Contract Number",
            "resolution": {
                "green": "Yes",
                "red": "No",
                "not_listed": "No",
            },
            "instructions": (
                "Take the member's current plan contract number from MARx, look "
                "it up in MA_Contract_Directory.json by 'Contract Number'. If the "
                "matching row's 'Highlight' is 'green', answer Yes. If it is "
                "'red', or the contract number is not present in the directory, "
                "answer No."
            ),
        }
    return None


def build_graph(
    nodes: list[dict],
    branches: list[dict],
    name: str = "MA OEP Decision Tree",
    subject: str = "MA OEP",
) -> dict:
    """Combine node + branch rows into a traversable decision-tree graph."""
    # Index branches by originating node, keyed on the (normalized) condition.
    edges_by_node: dict[str, dict[str, str]] = {}
    for b in branches:
        frm = b.get("from_node", "").strip()
        cond = b.get("condition", "").strip()
        to = b.get("to_node", "").strip()
        if not frm or not to:
            continue
        edges_by_node.setdefault(frm, {})[cond] = to

    # First pass: build a bare node table so we can look destinations up later.
    node_table: dict[str, dict] = {}
    for n in nodes:
        nid = n.get("node_id", "").strip()
        if not nid:
            continue
        outgoing = edges_by_node.get(nid, {})
        node_type = "decision" if outgoing else "outcome"
        entry = {
            "node_id": nid,
            "node_type": node_type,
            "label": n.get("label", ""),
            "question": n.get("question", ""),
            "notes": n.get("notes", ""),
        }
        if node_type == "outcome":
            entry["outcome"] = _classify_outcome(entry["label"])
        node_table[nid] = entry

    # Second pass: attach branches with a one-hop preview of the destination.
    for nid, entry in node_table.items():
        outgoing = edges_by_node.get(nid, {})
        if not outgoing:
            continue
        contract_hint = _contract_directory_hint(entry["question"], entry["notes"])
        if contract_hint:
            entry["evaluate_with"] = contract_hint
        branches_out = {}
        for cond, to in outgoing.items():
            dest = node_table.get(to, {})
            branches_out[cond] = {
                "to_node": to,
                "to_node_type": dest.get("node_type", "unknown"),
                "to_label": dest.get("label", ""),
                "to_outcome": dest.get("outcome"),
            }
        entry["branches"] = branches_out

    # Determine the root: a node that is never a branch destination.
    destinations = {to for edges in edges_by_node.values() for to in edges.values()}
    roots = [nid for nid in node_table if nid not in destinations and edges_by_node.get(nid)]
    root_node = roots[0] if roots else next(iter(node_table), None)

    contract_nodes = [nid for nid, e in node_table.items() if e.get("evaluate_with")]

    meta = {
        "name": name,
        "description": (
            f"Decision graph for determining {subject} eligibility. Start at "
            "'root_node' and, at each decision node, answer its Yes/No "
            "'question' using the member's data, then follow the matching entry "
            "under 'branches' to the next node. Stop when you reach a node of "
            "type 'outcome'; its 'outcome' field states the result and its "
            "'label'/'notes' explain the reasoning."
        ),
        "subject": subject,
        "root_node": root_node,
        "conditions": ["Yes", "No"],
        "node_types": {
            "decision": "Ask the Yes/No question, then follow the branch.",
            "outcome": "Terminal result; read 'outcome', 'label', and 'notes'.",
        },
        "outcome_values": {
            "eligible": f"Member qualifies (see the outcome 'label' for the "
            f"specific {subject} and 'notes' for scope).",
            "not_eligible": "Member does not qualify; 'label'/'notes' suggest "
            "next steps.",
        },
    }
    if contract_nodes:
        meta["external_data"] = {
            "ma_contract_directory": {
                "file": "MA_Contract_Directory.json",
                "used_by_nodes": contract_nodes,
                "purpose": (
                    "Some decision nodes ask whether the member's current "
                    "plan is highlighted green in the MA Contract Directory. "
                    "Resolve those by matching the member's contract number "
                    "to 'Contract Number' and reading 'Highlight' "
                    "(green -> Yes, red or missing -> No)."
                ),
            }
        }

    graph = {
        "meta": meta,
        "nodes": node_table,
    }
    return graph


def _condition_phrase(question: str, condition: str) -> str:
    """Render a decision's Yes/No answer as a short natural-language clause."""
    q = question.rstrip("? ").strip()
    verdict = "YES" if condition.strip().lower() == "yes" else "NO"
    return f"[{verdict}] {q}"


def enumerate_paths(graph: dict) -> list[dict]:
    """Depth-first enumerate every root-to-outcome path through the graph.

    Returns a list of path objects, each with the ordered list of decision
    steps taken (node, question, answer) and the terminal outcome. A visited
    set guards against any accidental cycle so enumeration always terminates.
    """
    nodes = graph["nodes"]
    root = graph["meta"]["root_node"]
    paths: list[dict] = []

    def walk(node_id: str, steps: list[dict], seen: frozenset) -> None:
        node = nodes.get(node_id, {})
        if node.get("node_type") == "outcome" or not node.get("branches"):
            label = node.get("label", "")
            question = node.get("question", "")
            # Some outcome rows keep the "next step" text in the question column
            # (e.g. "Determine if member qualifies for P-SEP..."). Surface it as
            # the notes when the dedicated notes cell is empty.
            notes = node.get("notes", "") or (
                question if question and question != label else ""
            )
            paths.append(
                {
                    "path_id": len(paths) + 1,
                    "steps": steps,
                    "outcome_node": node_id,
                    "outcome": node.get("outcome", "unknown"),
                    "outcome_label": label,
                    "outcome_notes": notes,
                }
            )
            return
        for condition, edge in node.get("branches", {}).items():
            to = edge["to_node"]
            if to in seen:
                continue  # cycle guard
            step = {
                "node": node_id,
                "label": node.get("label", ""),
                "question": node.get("question", ""),
                "answer": condition,
                "uses_contract_directory": "evaluate_with" in node,
            }
            walk(to, steps + [step], seen | {to})

    if root is not None:
        walk(root, [], frozenset({root}))
    return paths


def render_flattened_text(graph: dict, paths: list[dict]) -> str:
    """Render all enumerated paths as a plain-language, zero-traversal brief."""
    meta = graph["meta"]
    subject = meta.get("subject", meta.get("name", "ELIGIBILITY"))
    uses_contract = bool(meta.get("external_data", {}).get("ma_contract_directory"))
    lines: list[str] = []
    title = f"{subject} ELIGIBILITY — FLATTENED DECISION PATHS"
    lines.append(title)
    lines.append("=" * max(60, len(title)))
    lines.append("")
    lines.append(
        "Each rule below is one complete, independent path from start to a "
        "final result. Read a rule top to bottom: every bracketed [YES]/[NO] "
        "condition must ALL be true for that rule's outcome to apply. Find the "
        "single rule whose conditions all match the member; its RESULT is the "
        "answer. You do not need to follow node IDs or jump around — each rule "
        "already contains the full chain of reasoning."
    )
    lines.append("")
    if uses_contract:
        lines.append(
            "Contract Directory note: any condition marked (via MA Contract "
            "Directory) is resolved by taking the member's current plan contract "
            "number from MARx and looking it up in MA_Contract_Directory.json. "
            "Highlight 'green' => YES; 'red' or not listed => NO."
        )
        lines.append("")

    eligible = [p for p in paths if p["outcome"] == "eligible"]
    not_eligible = [p for p in paths if p["outcome"] == "not_eligible"]
    other = [p for p in paths if p["outcome"] not in ("eligible", "not_eligible")]

    def emit(group: list[dict], heading: str) -> None:
        if not group:
            return
        lines.append(heading)
        lines.append("-" * len(heading))
        for p in group:
            verdict = p["outcome"].upper().replace("_", " ")
            label = _WS_RE.sub(" ", p.get("outcome_label", "")).strip()
            result = f"Rule {p['path_id']}  =>  RESULT: {verdict}"
            if label and label.lower() != verdict.lower():
                result += f" — {label}"
            lines.append(result)
            for i, step in enumerate(p["steps"], 1):
                clause = _condition_phrase(step["question"], step["answer"])
                if step["uses_contract_directory"]:
                    clause += "  (via MA Contract Directory)"
                lines.append(f"   {i}. {clause}")
            notes = _WS_RE.sub(" ", p.get("outcome_notes", "")).strip()
            if notes and notes.lower() != label.lower():
                lines.append(f"   -> Why / next step: {notes}")
            lines.append("")

    emit(eligible, f"ELIGIBLE FOR {subject}")
    emit(not_eligible, f"NOT ELIGIBLE FOR {subject}")
    emit(other, "OTHER OUTCOMES")

    lines.append(f"Total distinct paths: {len(paths)}")
    return "\n".join(lines)


def _auto_discover(folder: str, filter_sub: str | None = None) -> tuple[str | None, str | None]:
    """Find the Nodes and Branches CSVs in a folder by filename.

    When several decision-tree CSV pairs exist in the folder, pass ``filter_sub``
    (a case-insensitive filename substring, e.g. 'ma oep' or 'u-p-s') to select
    the intended pair.
    """
    nodes = branches = None
    for path in glob.glob(os.path.join(folder, "*.csv")):
        low = os.path.basename(path).lower()
        if "decision tree" not in low:
            continue
        if filter_sub and filter_sub.lower() not in low:
            continue
        if "node" in low:
            nodes = path
        elif "branch" in low:
            branches = path
    return nodes, branches


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build an AI-readable MA OEP decision-tree JSON from the "
        "Nodes and Branches job-aid CSVs."
    )
    parser.add_argument("--nodes", help="Path to the Decision Tree Nodes CSV.")
    parser.add_argument("--branches", help="Path to the Decision Tree Branches CSV.")
    parser.add_argument(
        "--name",
        default="MA OEP Decision Tree",
        help="Human name for the tree (default: 'MA OEP Decision Tree').",
    )
    parser.add_argument(
        "--subject",
        default="MA OEP",
        help="Short subject used in descriptions/headings (default: 'MA OEP').",
    )
    parser.add_argument(
        "--filter",
        dest="filter_sub",
        help="Filename substring to disambiguate when multiple decision-tree "
        "CSV pairs exist (e.g. 'ma oep' or 'u-p-s').",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="MA_OEP_Decision_Tree.json",
        help="Output JSON path (default: MA_OEP_Decision_Tree.json). "
        "Use '-' for stdout.",
    )
    parser.add_argument("--indent", type=int, default=2, help="JSON indent (default: 2).")
    parser.add_argument("--encoding", help="Force a specific input encoding.")
    parser.add_argument(
        "--flat-output",
        default="MA_OEP_Decision_Tree_Flat.txt",
        help="Path for the flattened plain-language paths file "
        "(default: MA_OEP_Decision_Tree_Flat.txt). Use '' to skip.",
    )
    args = parser.parse_args()

    nodes_path, branches_path = args.nodes, args.branches
    if not nodes_path or not branches_path:
        folder = os.path.dirname(os.path.abspath(__file__))
        auto_nodes, auto_branches = _auto_discover(folder, args.filter_sub)
        nodes_path = nodes_path or auto_nodes
        branches_path = branches_path or auto_branches

    if not nodes_path or not branches_path:
        parser.error(
            "Could not locate both CSVs. Provide --nodes and --branches "
            "explicitly."
        )

    node_records = _read_records(nodes_path, args.encoding)
    branch_records = _read_records(branches_path, args.encoding)

    graph = build_graph(node_records, branch_records, name=args.name, subject=args.subject)
    paths = enumerate_paths(graph)
    # Embed the enumerated paths so the single JSON is usable both by traversal
    # and as flat rules; the separate text file is the pure zero-traversal view.
    graph["flattened_paths"] = paths
    payload = json.dumps(graph, indent=args.indent, ensure_ascii=False)

    if args.output == "-":
        sys.stdout.write(payload + "\n")
    else:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(payload)

    if args.flat_output:
        flat_text = render_flattened_text(graph, paths)
        with open(args.flat_output, "w", encoding="utf-8") as fh:
            fh.write(flat_text + "\n")

    n_decisions = sum(1 for e in graph["nodes"].values() if e["node_type"] == "decision")
    n_outcomes = sum(1 for e in graph["nodes"].values() if e["node_type"] == "outcome")
    print(
        f"Built graph: {len(graph['nodes'])} nodes "
        f"({n_decisions} decisions, {n_outcomes} outcomes), "
        f"root={graph['meta']['root_node']}; "
        f"enumerated {len(paths)} paths.",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()

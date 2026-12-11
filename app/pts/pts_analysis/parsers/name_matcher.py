import re
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Tuple


def _extract_vve_prefix(name: str) -> str:
    """
    Extract VVE number prefix for grouping.
    'VVE_15_CD_01_...'  → 'VVE_15'
    'VVE_17_ClinicialDirectory FilteredAPIS_04_...' → 'VVE_17'
    """
    match = re.match(r"(VVE_\d+)", name, re.IGNORECASE)
    return match.group(1).upper() if match else name[:6].upper()


def _similarity(a: str, b: str) -> float:
    """Sequence match ratio between two strings (0.0 → 1.0)."""
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


def build_name_mapping(
    sla_names: List[str],
    steady_names: List[str],
    min_similarity: float = 0.5,
) -> Dict[str, str]:
    """
    Build a mapping: sla_name → steady_state_name.

    Strategy:
      1. Exact match first.
      2. For unmatched, group by VVE prefix (VVE_15, VVE_17 etc.)
         and within each group find the best fuzzy match.
      3. Accept if similarity >= min_similarity.
      4. Report unmatched names.

    Returns:
        {
            "VVE_15_ClinicialDirectory_01...": "VVE_15_CD_01...",
            ...
        }
        (only SLA names that have a match in steady state)
    """
    sla_set    = set(sla_names)
    steady_set = set(steady_names)

    mapping: Dict[str, str] = {}

    # ── Step 1: exact matches ─────────────────────────────────────────────────
    exact = sla_set & steady_set
    for name in exact:
        mapping[name] = name

    unmatched_sla    = sla_set - steady_set
    unmatched_steady = steady_set - sla_set

    # ── Step 2: group unmatched by VVE prefix ─────────────────────────────────
    # build prefix → list of steady names
    steady_by_prefix: Dict[str, List[str]] = {}
    for name in unmatched_steady:
        prefix = _extract_vve_prefix(name)
        steady_by_prefix.setdefault(prefix, []).append(name)

    fuzzy_matched_steady: set = set()

    for sla_name in sorted(unmatched_sla):
        prefix = _extract_vve_prefix(sla_name)
        candidates = steady_by_prefix.get(prefix, [])

        if not candidates:
            print(f"[Matcher] ⚠️  No SS candidates for prefix '{prefix}': SLA='{sla_name}'")
            continue

        # find best candidate by similarity score
        best_match, best_score = max(
            ((c, _similarity(sla_name, c)) for c in candidates),
            key=lambda x: x[1],
        )

        if best_score >= min_similarity and best_match not in fuzzy_matched_steady:
            mapping[sla_name] = best_match
            fuzzy_matched_steady.add(best_match)
            print(
                f"[Matcher] 🔗 Fuzzy matched (score={best_score:.2f}): "
                f"'{sla_name}' → '{best_match}'"
            )
        else:
            print(
                f"[Matcher] ❌ No match (best={best_score:.2f}): "
                f"SLA='{sla_name}' best_candidate='{best_match}'"
            )

    # ── Step 3: report steady names with no SLA counterpart ──────────────────
    unmatched_after = unmatched_steady - fuzzy_matched_steady
    for name in sorted(unmatched_after):
        print(f"[Matcher] ℹ️  SS transaction has no SLA entry: '{name}'")

    print(f"\n[Matcher] Summary: exact={len(exact)} fuzzy={len(fuzzy_matched_steady)} "
          f"unmatched_sla={len(unmatched_sla) - len(fuzzy_matched_steady)} "
          f"unmatched_ss={len(unmatched_after)}")

    return mapping
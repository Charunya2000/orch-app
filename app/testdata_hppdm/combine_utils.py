"""
Combine / collapse rows by concatenating one or more columns with a separator.

Polars-only, streaming-friendly implementation that mirrors the pandas
prototype in ``app/testdata_hppdm/combine.py`` but is safe to run inside an
AKS pod with a bounded memory ceiling.

Semantics
---------
* Group input rows by ``grouping_cols`` (default = all columns except
  ``concat_cols``).
* For each group, join the values of every ``concat_cols`` column with
  ``separator`` (default ``~``) into a single string.
* Rows whose grouping-column values match collapse into one output row;
  rows that differ on any grouping column produce a separate output row,
  each carrying its own joined ``concat_cols`` value.
* The grouping key is built case-insensitively on whitespace-stripped
  values so callers don't need to pre-normalize the input file (parity
  with the pandas prototype's ``_group_key``).
* Original column order is preserved on the output.

Public API
----------
* ``build_combine_lazyframe`` - returns a ``pl.LazyFrame`` ready to
  collect or sink.
* ``run_combine_on_local_csv`` - end-to-end helper: scans an input CSV
  in streaming mode, applies the combine, and sinks the result to
  another CSV. Returns the number of output rows.
"""

from __future__ import annotations

import gc
import logging
import os
import time
from typing import Iterable, List, Optional, Sequence

# IMPORTANT: cap Polars worker threads BEFORE importing polars. Polars reads
# POLARS_MAX_THREADS at import time and pins its rayon thread pool to that
# value. Default = os.cpu_count(), which on an 8-core AKS node multiplies
# the per-thread group_by hash partition memory ~8x.
os.environ.setdefault("POLARS_MAX_THREADS", os.environ.get("HPPDM_POLARS_THREADS", "2"))

import polars as pl  # noqa: E402  (intentional: env var must be set first)

logger = logging.getLogger(__name__)


def _log_mem(stage: str) -> None:
    """Log RSS at a combine stage. Best-effort -- never fails the job."""
    try:
        import psutil  # local import to avoid a hard dependency at import time
        rss_mb = psutil.Process().memory_info().rss / (1024 * 1024)
        logger.info(f"combine[mem] {stage}: RSS={rss_mb:.1f} MB")
    except Exception:
        pass


_NAN_LITERAL = "nan"

# Unicode dash / hyphen variants that frequently sneak into copy-pasted column
# names (Word, Outlook, Confluence, JIRA descriptions, LLM JSON output).
# All of these get folded to ASCII '-' before column lookup so that, e.g.,
# "98\u2011Pvd_Reg_Spl" matches schema column "98-Pvd_Reg_Spl".
_DASH_TRANSLATION = str.maketrans({
    "\u2010": "-",  # HYPHEN
    "\u2011": "-",  # NON-BREAKING HYPHEN  <-- the one that just bit us
    "\u2012": "-",  # FIGURE DASH
    "\u2013": "-",  # EN DASH
    "\u2014": "-",  # EM DASH
    "\u2212": "-",  # MINUS SIGN
    "\u00ad": "",   # SOFT HYPHEN (zero-width, drop entirely)
    "\u200b": "",   # ZERO WIDTH SPACE
    "\u200c": "",   # ZERO WIDTH NON-JOINER
    "\u200d": "",   # ZERO WIDTH JOINER
    "\ufeff": "",   # BYTE ORDER MARK
    "\u00a0": " ",  # NO-BREAK SPACE -> regular space
})


def _canonicalize(name: str) -> str:
    """Fold Unicode dash variants and strip whitespace for column matching."""
    return str(name).translate(_DASH_TRANSLATION).strip()


def _normalize_columns(names: Iterable[str]) -> List[str]:
    """Strip whitespace + fold Unicode dashes on column names."""
    return [_canonicalize(name) for name in names]


def _resolve_columns(
    requested: Sequence[str],
    available: Sequence[str],
    *,
    label: str,
) -> List[str]:
    """Match requested column names to actual schema columns.

    Matching is tolerant of:
      * leading / trailing whitespace
      * case differences
      * Unicode dash / hyphen variants (en-dash, non-breaking hyphen, etc.)
      * stray zero-width characters
    """
    # Map canonical (case-folded, dash-normalized, stripped) -> actual schema name
    available_map = {_canonicalize(col).lower(): col for col in available}
    resolved: List[str] = []
    missing: List[str] = []
    for name in requested:
        canon = _canonicalize(name).lower()
        actual = available_map.get(canon)
        if actual is not None:
            resolved.append(actual)
        else:
            missing.append(name)
    if missing:
        raise ValueError(
            f"combine: {label} not found in input schema: {missing}. "
            f"Available columns: {list(available)[:25]}{'...' if len(available) > 25 else ''}"
        )
    return resolved


def build_combine_lazyframe(
    lf: pl.LazyFrame,
    *,
    concat_cols: Sequence[str],
    grouping_cols: Optional[Sequence[str]] = None,
    separator: str = "~",
    drop_empty: bool = True,
    preserve_int_cols: Optional[Sequence[str]] = None,
    case_insensitive: bool = False,
    maintain_order: bool = False,
) -> pl.LazyFrame:
    """Return a LazyFrame that collapses ``lf`` by concatenating ``concat_cols``.

    Parameters
    ----------
    lf:
        Input lazy frame. All columns are expected to be ``pl.Utf8``; callers
        should ``scan_csv(..., infer_schema_length=0)`` to guarantee that.
    concat_cols:
        Columns whose values will be joined per group with ``separator``.
    grouping_cols:
        Columns to group by. ``None`` (default) means *all columns except
        ``concat_cols``*, matching the pandas prototype.
    separator:
        Join character. Default ``"~"``.
    drop_empty:
        When ``True``, null / empty / "nan" string values are dropped before
        joining. Empty groups produce ``""``.
    preserve_int_cols:
        Optional list of columns to cast back to nullable ``Int64`` on output
        (e.g. NPI columns) so downstream CSV writers don't render them as
        floating-point with a trailing ``.0``.
    case_insensitive:
        When ``True``, group rows that differ only in case / leading-trailing
        whitespace on grouping columns. Costs memory because per-group
        normalized key columns must be materialized; default ``False`` for
        the AKS memory ceiling.
    maintain_order:
        Pass-through to ``group_by``. ``False`` (default) is significantly
        cheaper than ``True`` for high-cardinality grouping.
    """
    if not concat_cols:
        raise ValueError("combine: concat_cols must contain at least one column")

    # Strip whitespace from headers (parity with combine.py)
    schema_names = list(lf.collect_schema().names())
    stripped = _normalize_columns(schema_names)
    if stripped != schema_names:
        lf = lf.rename(dict(zip(schema_names, stripped)))
        schema_names = stripped

    concat_cols_resolved = _resolve_columns(concat_cols, schema_names, label="concat_cols")
    if grouping_cols is None:
        grouping_cols_resolved = [c for c in schema_names if c not in concat_cols_resolved]
    else:
        grouping_cols_resolved = _resolve_columns(
            grouping_cols, schema_names, label="grouping_cols"
        )
        overlap = set(grouping_cols_resolved) & set(concat_cols_resolved)
        if overlap:
            raise ValueError(
                f"combine: columns appear in both grouping_cols and concat_cols: {sorted(overlap)}"
            )

    if not grouping_cols_resolved:
        raise ValueError("combine: at least one grouping column is required")

    # Build aggregation expressions for the concat columns. Note: NO redundant
    # `cast(pl.Utf8)` here -- scan_csv(infer_schema_length=0) already produced
    # Utf8, and an extra cast forces a full column rematerialization that
    # roughly doubles peak memory for the concat columns.
    agg_exprs: List[pl.Expr] = []
    for c in concat_cols_resolved:
        col_expr = pl.col(c)
        if drop_empty:
            col_expr = col_expr.filter(
                col_expr.is_not_null()
                & (col_expr.str.strip_chars() != "")
                & (col_expr.str.to_lowercase() != _NAN_LITERAL)
            )
        agg_exprs.append(col_expr.str.join(separator).alias(c))

    if case_insensitive:
        # Materialize normalized key columns and group by them. We keep the
        # original-case grouping columns via `first()` so output casing
        # matches the first occurrence (parity with the pandas prototype).
        key_aliases = [f"__k_{i}" for i in range(len(grouping_cols_resolved))]
        lf = lf.with_columns(
            [
                pl.col(c).fill_null("").str.strip_chars().str.to_lowercase().alias(alias)
                for c, alias in zip(grouping_cols_resolved, key_aliases)
            ]
        )
        first_exprs = [pl.col(c).first().alias(c) for c in grouping_cols_resolved]
        lf = lf.group_by(key_aliases, maintain_order=maintain_order).agg(first_exprs + agg_exprs)
    else:
        # Group directly on the original columns -- no synthetic key column,
        # no extra allocations. Each grouping column already appears in the
        # output schema after group_by.
        lf = lf.group_by(grouping_cols_resolved, maintain_order=maintain_order).agg(agg_exprs)

    # Restore original column order; this also drops any synthetic key cols.
    lf = lf.select(schema_names)

    # Optional Int64 cast for identifier columns to avoid `.0` formatting
    if preserve_int_cols:
        int_cols = _resolve_columns(
            preserve_int_cols, schema_names, label="preserve_int_cols"
        )
        if int_cols:
            lf = lf.with_columns(
                [
                    pl.when(pl.col(c).is_null() | (pl.col(c).str.strip_chars() == ""))
                    .then(None)
                    .otherwise(pl.col(c))
                    .cast(pl.Int64, strict=False)
                    .alias(c)
                    for c in int_cols
                ]
            )

    return lf


def _try_release_memory_to_os() -> None:
    """Best-effort: ask the C allocator to release freed arenas back to the OS.

    On Linux glibc this calls ``malloc_trim(0)``, which is the only reliable
    way to shrink RSS after a large transient allocation -- Python's ``gc``
    only touches the Python heap, not Rust/C arenas. No-op on Windows / musl.
    """
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.malloc_trim(0)
    except Exception:
        pass


# Polars' streaming engine pre-allocates large per-runtime chunk buffers and
# spill scratch space that dominate RSS on small/medium inputs and never get
# returned to the OS by ``gc.collect`` (they live in the Rust allocator). On
# AKS we want a hard, predictable memory ceiling, so the streaming engine is
# OFF by default. Re-enable it explicitly for genuinely huge inputs by
# setting ``HPPDM_COMBINE_USE_STREAMING=1``.
_USE_STREAMING_ENGINE = os.environ.get("HPPDM_COMBINE_USE_STREAMING", "0") == "1"


def _sink_csv_with_fallback(
    lf: pl.LazyFrame,
    output_path: str,
    *,
    separator: str,
    include_header: bool = True,
    input_size_bytes: int = 0,  # kept for log compatibility; unused
) -> None:
    """Write a LazyFrame to CSV with a hard memory ceiling.

    Default path: ``lf.collect().write_csv(...)``. Peak RSS is bounded by
    the size of the *grouped* output (typically a small fraction of the
    input), not by the streaming engine's runtime overhead.

    When ``HPPDM_COMBINE_USE_STREAMING=1``, the new Polars streaming engine
    is tried first; this is only worth doing when the input is large enough
    that the per-runtime overhead is amortized.
    """
    logger.info(
        f"combine: sink strategy = {'streaming' if _USE_STREAMING_ENGINE else 'eager'} "
        f"(input={input_size_bytes / (1024 * 1024):.1f} MB)"
    )

    if _USE_STREAMING_ENGINE:
        try:
            lf.sink_csv(
                output_path,
                separator=separator,
                include_header=include_header,
                engine="streaming",
            )
            _log_mem("after sink_csv(engine=streaming)")
            _try_release_memory_to_os()
            return
        except TypeError:
            pass
        except (pl.exceptions.ComputeError, pl.exceptions.InvalidOperationError) as e:
            logger.warning("combine: sink_csv(engine=streaming) failed (%s); falling back to eager", e)

    df = lf.collect()
    _log_mem("after collect (eager)")
    try:
        df.write_csv(output_path, separator=separator, include_header=include_header)
    finally:
        del df
        gc.collect()
        _try_release_memory_to_os()
        _log_mem("after write_csv + gc + malloc_trim")


def _count_csv_data_rows(path: str) -> int:
    """Count data rows in a CSV by streaming raw bytes -- O(file size) time, O(1) memory."""
    newlines = 0
    chunk_size = 1 << 20  # 1 MiB
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            newlines += chunk.count(b"\n")
    # Subtract header line; if file is empty, return 0.
    return max(newlines - 1, 0)


def run_combine_on_local_csv(
    input_path: str,
    output_path: str,
    *,
    concat_cols: Sequence[str],
    grouping_cols: Optional[Sequence[str]] = None,
    separator: str = "|",
    output_separator: Optional[str] = None,
    encoding: str = "utf8",
    concat_separator: str = "~",
    drop_empty: bool = True,
    preserve_int_cols: Optional[Sequence[str]] = None,
) -> int:
    """End-to-end combine on a local CSV file.

    Parameters
    ----------
    input_path / output_path:
        Local filesystem paths. Caller is responsible for cleanup.
    separator / output_separator:
        Field separator on input / output. ``output_separator`` defaults to
        ``separator`` when ``None``.
    encoding:
        Polars only natively supports ``utf8`` and ``utf8-lossy`` for
        ``scan_csv``. For non-UTF-8 source files (e.g. ``latin1``,
        ``Windows-1252``) the caller should pre-decode to UTF-8 when
        downloading the blob; we pass ``utf8-lossy`` for safety.
    concat_separator:
        Join character used per group inside ``concat_cols``.
    """
    out_sep = output_separator if output_separator is not None else separator
    polars_encoding = "utf8" if encoding.lower() in {"utf8", "utf-8"} else "utf8-lossy"

    try:
        in_size_mb = os.path.getsize(input_path) / (1024 * 1024)
    except OSError:
        in_size_mb = -1.0
    logger.info(
        f"combine: starting run_combine_on_local_csv input={input_path} "
        f"size={in_size_mb:.1f} MB sep={separator!r} encoding={polars_encoding} "
        f"polars_max_threads={os.environ.get('POLARS_MAX_THREADS', 'default')}"
    )
    _log_mem("start")
    t0 = time.monotonic()

    lf = pl.scan_csv(
        input_path,
        separator=separator,
        encoding=polars_encoding,
        has_header=True,
        infer_schema_length=0,  # all-Utf8 read - safest for mixed content
        truncate_ragged_lines=True,
        low_memory=True,        # smaller per-batch buffers; trades a bit of CPU for RAM
        rechunk=False,          # do NOT rechunk after read -- large contiguous allocs hurt
    )

    lf = build_combine_lazyframe(
        lf,
        concat_cols=concat_cols,
        grouping_cols=grouping_cols,
        separator=concat_separator,
        drop_empty=drop_empty,
        preserve_int_cols=preserve_int_cols,
    )
    _log_mem("after build_combine_lazyframe (plan only)")

    _sink_csv_with_fallback(
        lf,
        output_path,
        separator=out_sep,
        include_header=True,
        input_size_bytes=int(in_size_mb * 1024 * 1024) if in_size_mb > 0 else 0,
    )

    # Drop the lazy plan reference + collect cycles before the (cheap) count.
    del lf
    for _ in range(3):
        gc.collect()
    _try_release_memory_to_os()
    _log_mem("after sink + gc + malloc_trim")

    row_count = _count_csv_data_rows(output_path)
    logger.info(
        f"combine: finished output={output_path} rows={row_count} "
        f"elapsed={time.monotonic() - t0:.1f}s"
    )
    return row_count

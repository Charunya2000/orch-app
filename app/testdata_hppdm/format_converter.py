import gc
import uuid
import logging
import asyncio
import traceback
import ctypes
import platform
import charset_normalizer as chardet
from datetime import datetime, timedelta
from typing import Optional, Dict, List, Iterator
from io import BytesIO

import polars as pl
import openpyxl
import re

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from azure.storage.blob import (
    BlobServiceClient,
    generate_blob_sas,
    BlobSasPermissions,
)
from azure.core.exceptions import ResourceNotFoundError

from app.config import Config
from app.testdata_hppdm.azure_blob_job_store import AzureBlobJobStore
from app.testdata_hppdm.azure_blob_utils import append_batch_to_azure_blob
from app.testdata_hppdm.memory_utils import track_memory_usage


logger = logging.getLogger(__name__)

logging.getLogger("azure.storage.blob._shared").setLevel(logging.WARNING)
logging.getLogger("azure.storage.blob._download").setLevel(logging.WARNING)
logging.getLogger("azure.core.pipeline").setLevel(logging.WARNING)
logging.getLogger("urllib3.connectionpool").setLevel(logging.WARNING)

format_router = APIRouter()
global_config = Config()
job_store = AzureBlobJobStore(global_config.AZURE_BLOB_STRING)

CONTAINER_NAME         = "hptsapis"
BLOB_PREFIX_TEMP       = "HPPDM_TESTDATA/FORMAT_TEMP"
BLOB_PREFIX_OUTPUT     = "HPPDM_TESTDATA/FORMAT_OUTPUT"
TARGET_SEPARATOR       = "|"
TARGET_ENCODING        = "utf-8"
DEFAULT_BATCH_SIZE     = int(getattr(global_config, "FORMAT_BATCH_SIZE", 10_000))
PROGRESS_INTERVAL_ROWS = 50_000


# ── Pydantic Models ──────────────────────────────────────────────────────────

class SasUploadRequest(BaseModel):
    file_name:  str
    issue_key:  Optional[str] = None
    mapping_job_id:  Optional[str] = None

class SasUploadResponse(BaseModel):
    job_id:    str
    sas_url:   str
    blob_name: str
    message:   str

class ConfirmUploadRequest(BaseModel):
    job_id: str

class ConfirmUploadResponse(BaseModel):
    job_id:        str
    status:        str
    message:       str
    file_name:     Optional[str]   = None
    file_size_mb:  Optional[float] = None

class ConvertRequest(BaseModel):
    job_id:              str
    mapping_job_id:      Optional[str] = None
    mapping_sheet_idx:   int = 0          # Tab1 = sheet index 0
    mapping_target_col:  str = "Standard Trigger File"          # Col F (1-based) = Standard Trigger File
    mapping_source_col:  Optional[str] = None         # If None, uses column after target column
    data_sheet_idx:      int = 3          # Tab4 = sheet index 3
    source_encoding:     Optional[str] = "auto"

class ConvertResponse(BaseModel):
    job_id:           str
    status:           str
    message:          str
    mapping_columns:  Optional[int] = None

class FormatJobStatus(BaseModel):
    job_id:         str
    status:         str
    message:        str
    file_path:      Optional[str] = None
    source_file:    Optional[str] = None
    output_file:    Optional[str] = None
    row_count:      Optional[int] = None
    sharepoint_url: Optional[str] = None

# ── Helper: parse connection string ─────────────────────────────────────────

def _parse_connection_string(cs: str) -> dict:
    parts = dict(s.split("=", 1) for s in cs.split(";") if "=" in s)
    return {"account_name": parts.get("AccountName"), "account_key": parts.get("AccountKey")}

def _sanitize_filename(file_name: str) -> str:
    """
    Clean file name for safe blob storage:
    - Remove path separators (security)
    - Replace spaces with underscores
    - Remove special characters except dash, dot, underscore
    - Collapse multiple underscores
    - Preserve extension
    """
    # Strip any directory traversal
    name = file_name.replace("\\", "/").split("/")[-1]
    
    # Split name and extension
    if "." in name:
        base, ext = name.rsplit(".", 1)
        ext = ext.lower()
    else:
        base, ext = name, ""
    
    # Replace spaces with underscores
    base = base.replace(" ", "_")
    
    # Remove anything that's not alphanumeric, dash, underscore
    base = re.sub(r"[^\w\-]", "", base)
    
    # Collapse multiple underscores
    base = re.sub(r"_+", "_", base).strip("_")
    
    return f"{base}.{ext}" if ext else base

# ── Mapping loader ────────────────────────────────────────────────────────────
def _load_mapping_from_excel(
    excel_bytes: bytes,
    mapping_sheet_idx: int,
    target_col_name: str,
    source_col_name: Optional[str] = None,
    
) -> Dict:
    
    wb = openpyxl.load_workbook(BytesIO(excel_bytes), read_only=True, data_only=True)
    ws = wb.worksheets[mapping_sheet_idx]

    header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True))
    headers = [str(h).strip() if h else "" for h in header_row]

    try:
        target_col_idx = headers.index(target_col_name)
        
        # If source_col_name not provided, use the column immediately after target
        if source_col_name is None:
            if target_col_idx + 1 < len(headers):
                source_col_idx = target_col_idx + 1
                logger.info(f"Source column auto-detected: '{headers[source_col_idx]}' (position {source_col_idx})")
            else:
                raise ValueError(f"Target column '{target_col_name}' is the last column. Cannot auto-detect source column.")
        else:
            source_col_idx = headers.index(source_col_name)
            
    except ValueError as e:
        if "is not in list" in str(e):
            raise ValueError(
                f"Column not found. Available: {headers}. "
                f"Looking for: '{source_col_name}', '{target_col_name}'"
            )
        raise

    rename:       Dict[str, str]       = {}  # src → target
    multi_concat: Dict[str, List[str]] = {}  # target → [src1, src2, ...]
    order:        List[str]            = []
    seen_targets: set                  = set()
    # Track sources per target to avoid O(n) list scans
    seen_in_target: Dict[str, set]     = {}

    for row in ws.iter_rows(min_row=2, max_row=351, values_only=True):  # read exactly 350 data rows
        # ── Get target value (required) ───────────────────────────────────
        tgt_raw = row[target_col_idx] if len(row) > target_col_idx else None
        if not tgt_raw:
            continue

        tgt = str(tgt_raw).strip()
        if not tgt or tgt.lower() in ("null", "nan", "none", "n/a"):
            continue

        # Add target to order (one target per row — no \n splitting on target)
        if tgt not in seen_targets:
            order.append(tgt)
            seen_targets.add(tgt)

        # ── Get source value (optional) ───────────────────────────────────
        src_raw = row[source_col_idx] if len(row) > source_col_idx else None
        if not src_raw:
            continue  # target recorded, but no source to map from

        src_str = str(src_raw).strip()
        if not src_str or src_str.lower() in ("null", "nan", "none", "n/a"):
            continue

        # Split source on \n — a cell with two values means many-to-one concat
        sources = [
            s.strip() for s in src_str.split("\n")
            if s.strip() and s.strip().lower() not in ("null", "nan", "none", "n/a")
        ]
        if not sources:
            continue

        # Build rename: every source col → this target
        for src in sources:
            rename[src] = tgt

        # Build multi_concat: target → [all source cols]
        if tgt not in multi_concat:
            multi_concat[tgt] = []
            seen_in_target[tgt] = set()
        
        for src in sources:
            if src not in seen_in_target[tgt]:  # O(1) set lookup instead of O(n) list scan
                multi_concat[tgt].append(src)
                seen_in_target[tgt].add(src)
    wb.close()
    del seen_in_target  # No longer needed after mapping is built

    many_to_one = {t: s for t, s in multi_concat.items() if len(s) > 1}
    logger.info(
        f"Mapping loaded: {len(order)} target columns, "
        f"{len(rename)} source mappings, "
        f"{len(many_to_one)} many-to-one concat groups"
    )
    return {"rename": rename, "order": order, "multi_concat": multi_concat}

# ── Column mapping application (Polars) ─────────────────────────────────────
def _apply_mapping_polars(df: pl.DataFrame, mapping: Dict) -> pl.DataFrame:
    rename_map    = mapping["rename"]       # src → first target
    multi_concat  = mapping["multi_concat"] # target → [sources]  (many src → one tgt)
    target_order  = mapping["order"]
    existing_cols = set(df.columns)  # Reuse this set throughout

    handled_sources: set = set()

    logger.info(f"Applying mapping: {len(rename_map)} renames, {len(target_order)} target columns")

    # ── STEP 1: Many source cols → one target col (concat with ",") ───────
    concat_exprs = []
    for target, sources in multi_concat.items():
        present = [s for s in sources if s in existing_cols]
        if len(present) < 2:
            continue
        concat_exprs.append(
            pl.concat_str(
                [pl.col(s).fill_null("").cast(pl.Utf8) for s in present],
                separator=",",
                ignore_nulls=True,
            ).alias(target)
        )
        handled_sources.update(present)

    if concat_exprs:
        df = df.with_columns(concat_exprs)

    # ── STEP 1b: One source col → many target cols (copy/duplicate value) ─
    # Build reverse map: src → [all targets it feeds]
    src_to_targets: Dict[str, List[str]] = {}
    
    # Add targets from multi_concat single-source entries
    for target, sources in multi_concat.items():
        present = [s for s in sources if s in existing_cols]
        if len(present) == 1:
            src_to_targets.setdefault(present[0], []).append(target)

    duplicate_exprs = []
    one_to_many_handled: set = set()
    for src, targets in src_to_targets.items():
        if src not in existing_cols or src in handled_sources:
            continue
        if len(targets) < 2:
            continue  # 1-to-1 handled by rename below
        # Copy source value into each target col
        for tgt in targets:
            duplicate_exprs.append(
                pl.col(src).cast(pl.Utf8).alias(tgt)
            )
        one_to_many_handled.add(src)

    if duplicate_exprs:
        df = df.with_columns(duplicate_exprs)
    handled_sources.update(one_to_many_handled)

    # ── STEP 2: 1-to-1 rename ─────────────────────────────────────────────
    simple_rename = {
        src: tgt
        for src, tgt in rename_map.items()
        if src in existing_cols and src not in handled_sources
    }
    if simple_rename:
        df = df.rename(simple_rename)

    # ── STEP 3: Empty col for targets with no source ──────────────────────
    # Reuse existing_cols and update it instead of creating new set
    existing_cols = set(df.columns)
    missing = [t for t in target_order if t not in existing_cols]
    if missing:
        df = df.with_columns([
            pl.lit(None).cast(pl.Utf8).alias(c) for c in missing
        ])

    # ── STEP 4: Final ordered select ──────────────────────────────────────
    
    return df.select(target_order)
# ── Chunk iterators ──────────────────────────────────────────────────────────

def _iter_txt_blob_chunks(
    blob_client,
    encoding: str,
    batch_size: int,
) -> Iterator[pl.DataFrame]:
    """
    Stream a pipe-delimited TXT blob using Polars read_csv_batched.
    infer_schema_length=0 forces all Utf8 — zero type inference overhead.
    """
    # Stream directly without buffering entire file
    download_stream = blob_client.download_blob()
    
    # Create BytesIO and populate it for Polars (unfortunately Polars needs seekable stream)
    buffer = BytesIO()
    for chunk in download_stream.chunks():
        buffer.write(chunk)
    buffer.seek(0)
    del download_stream
    gc.collect()

    reader = pl.read_csv_batched(
        buffer,
        separator="|",
        has_header=True,
        infer_schema_length=0,
        null_values=["NULL", "null", ""],
        batch_size=batch_size,
        encoding=encoding if encoding != "auto" else "utf8",
        ignore_errors=True,
    )

    while True:
        batches = reader.next_batches(1)
        if not batches:
            break
        batch_df = batches[0]
        batch_df = batch_df.rename({c: c.strip() for c in batch_df.columns})
        yield batch_df
        del batch_df
        del batches

    del reader  # release before buffer so BytesIO refcount drops to zero immediately
    buffer.close()
    del buffer
    gc.collect()


def _iter_xlsx_blob_chunks(
    blob_bytes: bytes,
    sheet_idx: int,
    batch_size: int,
) -> Iterator[pl.DataFrame]:
    """
    Stream XLSX row-by-row using openpyxl read_only=True.
    Only a sliding window of rows is kept in memory at any time.

    ⚠️  Full XLSX bytes must be buffered first (ZIP format limitation).
        For 1M rows expect ~50-200 MB for the raw bytes — unavoidable.
    """
    wb       = openpyxl.load_workbook(BytesIO(blob_bytes), read_only=True, data_only=True)
    ws       = wb.worksheets[sheet_idx]
    rows_iter = ws.iter_rows(values_only=True)

    # Read raw headers and ensure uniqueness
    raw_headers = [
        str(c).strip() if c is not None else f"col_{i}"
        for i, c in enumerate(next(rows_iter))
    ]
    
    # Make headers unique by appending suffix to duplicates
    headers = []
    seen = {}
    for h in raw_headers:
        if h in seen:
            seen[h] += 1
            headers.append(f"{h}_{seen[h]}")
        else:
            seen[h] = 0
            headers.append(h)

    batch: List[List] = []
    for row in rows_iter:
        # Keep as list instead of tuple to reduce allocations
        batch.append(["" if v is None else str(v) for v in row])
        if len(batch) >= batch_size:
            yield _rows_to_polars(headers, batch)
            batch.clear()

    if batch:
        yield _rows_to_polars(headers, batch)

    wb.close()
    gc.collect()


def _rows_to_polars(headers: List[str], rows: List[List]) -> pl.DataFrame:
    """Convert list of row lists → Polars DataFrame (all Utf8)."""
    # Direct construction is more memory efficient than dict comprehension
    # Pre-allocate lists for each column
    num_cols = len(headers)
    col_data = {h: [] for h in headers}
    
    for row in rows:
        row_len = len(row)
        for i, h in enumerate(headers):
            col_data[h].append(row[i] if i < row_len else "")
    
    return pl.DataFrame(col_data, schema={h: pl.Utf8 for h in headers})

# ── Endpoints ────────────────────────────────────────────────────────────────

@format_router.post("/format/get-upload-url", response_model=SasUploadResponse)
async def get_upload_url(request: SasUploadRequest):
    """Generate a SAS URL scoped to a specific blob for direct client upload."""
    try:
        if not request.file_name or not request.file_name.strip():
            raise ValueError("file_name cannot be empty")
        if "." not in request.file_name:
            raise ValueError("file_name must include a file extension (.txt, .xlsx)")

        file_ext = request.file_name.rsplit(".", 1)[-1].lower()
        if file_ext not in {"txt", "xlsx"}:
            raise ValueError(f"File type .{file_ext} not supported. Allowed: .txt, .xlsx")

        job_id    = str(uuid.uuid4())
        issue_key = request.issue_key or f"FORMAT-{job_id[:8]}"
        safe_name = _sanitize_filename(request.file_name)
        blob_name = f"{BLOB_PREFIX_TEMP}/{issue_key}_{job_id[:8]}_{safe_name}"

        conn = _parse_connection_string(global_config.AZURE_BLOB_STRING)
        if not conn["account_name"] or not conn["account_key"]:
            raise ValueError("Could not parse Azure Storage credentials")

        with BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING) as blob_service:
            container_client = blob_service.get_container_client(CONTAINER_NAME)
            try:
                container_client.get_container_properties()
            except ResourceNotFoundError:
                container_client.create_container()

        sas_token = generate_blob_sas(
            account_name=conn["account_name"],
            container_name=CONTAINER_NAME,
            blob_name=blob_name,
            account_key=conn["account_key"],
            permission=BlobSasPermissions(write=True, create=True),
            expiry=datetime.utcnow() + timedelta(hours=1),
        )
        sas_url = f"https://{conn['account_name']}.blob.core.windows.net/{CONTAINER_NAME}/{blob_name}?{sas_token}"

        job_store.insert_job({
            "job_id": job_id,
            "status": "Pending",
            "message": f"Upload URL generated for {safe_name}.",
            "issue_key": issue_key,
            "original_filename": request.file_name,
            "blob_name": blob_name,
            "file_extension": file_ext,
            "container": CONTAINER_NAME,
            "job_type": "format_conversion",
            "mapping_job_id": request.mapping_job_id,   # ← store it here
            "created_at": datetime.now(),
            "updated_at": datetime.now(),
        })

        logger.info(f"SAS upload URL generated: job={job_id} blob={blob_name}")
        return SasUploadResponse(
            job_id=job_id, sas_url=sas_url, blob_name=blob_name,
            message="PUT to sas_url to upload. Token valid 1 hour.",
        )

    except Exception as e:
        logger.error(f"get_upload_url failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@format_router.post("/format/confirm-upload", response_model=ConfirmUploadResponse)
async def confirm_upload(request: ConfirmUploadRequest):
    """Verify the file exists in Blob and mark job as Uploaded."""
    try:
        job = job_store.find_one({"job_id": request.job_id})
        if not job:
            raise HTTPException(status_code=404, detail=f"Job {request.job_id} not found")

        blob_name = job.get("blob_name")
        if not blob_name:
            raise HTTPException(status_code=400, detail="Job has no blob_name")

        file_size_mb = None
        with BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING) as blob_service:
            blob_client = blob_service.get_blob_client(container=CONTAINER_NAME, blob=blob_name)
            try:
                props        = blob_client.get_blob_properties()
                file_size_mb = props.size / (1024 * 1024)
            except Exception:
                raise HTTPException(
                    status_code=404,
                    detail="File not found in Azure Blob. Upload first using the SAS URL.",
                )

        job_store.update_one({"job_id": request.job_id}, {
            "status": "Uploaded",
            "message": f"File uploaded ({file_size_mb:.2f} MB). Ready for conversion.",
            "file_size_mb": file_size_mb,
            "updated_at": datetime.now(),
        })

        return ConfirmUploadResponse(
            job_id=request.job_id, status="Uploaded",
            message=f"File uploaded ({file_size_mb:.2f} MB). Ready for conversion.",
            file_name=job.get("original_filename"),
            file_size_mb=round(file_size_mb, 2),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"confirm_upload failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
    
@format_router.post("/format/convert", response_model=ConvertResponse)
async def convert_file(request: ConvertRequest):
    try:
        job = job_store.find_one({"job_id": request.job_id})
        if not job:
            raise HTTPException(status_code=404, detail=f"Job {request.job_id} not found")
        if job.get("status") not in ("Uploaded", "Failed"):
            raise HTTPException(status_code=400,
                detail=f"Job is '{job.get('status')}'. Must be 'Uploaded' to convert.")

        # Mapping and data live in the same uploaded XLSX blob
        mapping_blob_name = job["blob_name"]
        logger.info(f"Using blob for mapping + data: {mapping_blob_name}")

        job_store.update_one({"job_id": request.job_id}, {
            "status": "Processing",
            "message": "Starting conversion...",
            "updated_at": datetime.now(),
        })

        asyncio.create_task(_process_file_conversion(
            job_id=request.job_id,
            blob_name=job["blob_name"],
            source_encoding=request.source_encoding or "auto",
            mapping_blob_name=mapping_blob_name,
            mapping_sheet_idx=request.mapping_sheet_idx,
            mapping_source_col=request.mapping_source_col,
            mapping_target_col=request.mapping_target_col,
            data_sheet_idx=request.data_sheet_idx,
            original_filename=job.get("original_filename", "output"),
            issue_key=job.get("issue_key", "FORMAT"),
        ))

        return ConvertResponse(
            job_id=request.job_id,
            status="Processing",
            message="Conversion started.",
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"convert_file failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))

@format_router.get("/format/status/{job_id}", response_model=FormatJobStatus)
async def get_format_status(job_id: str):
    """Poll conversion job status."""
    try:
        job = job_store.find_one({"job_id": job_id})
        if not job:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

        response = FormatJobStatus(
            job_id=job_id,
            status=job.get("status", "Unknown"),
            message=job.get("message", ""),
            source_file=job.get("original_filename"),
            output_file=job.get("output_blob_name"),
            row_count=job.get("row_count"),
            sharepoint_url=job.get("sharepoint_url"),
        )
        if job.get("status") == "Completed" and job.get("file_id"):
            response.file_path = f"/api/v3/hppdm/format/download/{job['file_id']}"
        return response

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@format_router.get("/format/download/{file_id}")
async def download_converted_file(file_id: str):
    """Stream the converted output file in 2MB chunks."""
    try:
        track_memory_usage("Starting format file download")
        job = job_store.find_one({"file_id": file_id}) or job_store.find_one({"job_id": file_id})
        if not job:
            raise HTTPException(status_code=404, detail=f"File/job {file_id} not found")
        if job.get("status") != "Completed":
            raise HTTPException(
                status_code=400,
                detail=f"File not ready. Status: {job.get('status')}. {job.get('message', '')}",
            )

        blob_name = job.get("output_blob_name") or job.get("file_name")
        if not blob_name:
            raise HTTPException(status_code=404, detail="No output file found for this job")

        with BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING) as blob_service:
            _props_client = blob_service.get_blob_client(container=CONTAINER_NAME, blob=blob_name)
            try:
                props      = _props_client.get_blob_properties()
                total_size = props.size
            except Exception:
                raise HTTPException(status_code=404, detail=f"Output blob not found: {blob_name}")

        _conn_str  = global_config.AZURE_BLOB_STRING
        _blob_name = blob_name

        def stream_blob():
            with BlobServiceClient.from_connection_string(_conn_str) as _svc:
                _client = _svc.get_blob_client(container=CONTAINER_NAME, blob=_blob_name)
                for chunk in _client.download_blob().chunks():
                    yield chunk

        original      = job.get("original_filename", "converted_file")
        base_name     = original.rsplit(".", 1)[0] if "." in original else original
        download_name = f"{base_name}_converted.txt"

        return StreamingResponse(
            stream_blob(),
            media_type="text/plain",
            headers={
                "Content-Disposition": f"attachment; filename={download_name}",
                "Content-Length": str(total_size),
            },
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"download failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))

# ── Background conversion task ────────────────────────────────────────────────

async def _process_file_conversion(
    job_id: str,
    blob_name: str,
    source_encoding: str,
    mapping_blob_name: str,
    mapping_sheet_idx: int,
    mapping_source_col: str,
    mapping_target_col: str,
    data_sheet_idx: int,
    original_filename: str,
    issue_key: str,
):
    try:
        track_memory_usage(f"Start conversion job={job_id}")
        with BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING) as blob_service:

            # ── 1. Load mapping workbook (small, full read is OK) ─────────────
            _update(job_id, "Loading mapping file...")
            mapping_client = blob_service.get_blob_client(container=CONTAINER_NAME, blob=mapping_blob_name)
            mapping_bytes  = mapping_client.download_blob().readall()
            mapping        = _load_mapping_from_excel(
                mapping_bytes, mapping_sheet_idx, mapping_target_col, mapping_source_col
            )
            del mapping_bytes
            gc.collect()
            _update(job_id, f"Mapping loaded: {len(mapping['order'])} target columns.")

            # ── 2. Prepare data blob client ───────────────────────────────────
            data_client = blob_service.get_blob_client(container=CONTAINER_NAME, blob=blob_name)
            file_ext    = original_filename.rsplit(".", 1)[-1].lower() if "." in original_filename else "txt"

            # ── 3. Detect encoding (TXT only) ─────────────────────────────────
            if file_ext == "txt" and source_encoding == "auto":
                source_encoding = await _detect_encoding(data_client)
            logger.info(f"Encoding: {source_encoding}, format: {file_ext}")

            # ── 4. Build output blob name ─────────────────────────────────────
            unique_id        = str(uuid.uuid4())
            safe_base        = (
                original_filename.rsplit(".", 1)[0].replace(" ", "_")
                if "." in original_filename else original_filename
            )
            output_blob_name = f"{BLOB_PREFIX_OUTPUT}/{issue_key}_{safe_base}_{unique_id[:8]}.txt"

            # ── 5. Stream chunks → map → append to output blob ────────────────
            _update(job_id, f"Converting {file_ext.upper()} file...")
            total_rows = 0
            is_first   = True
            xlsx_bytes = None

            if file_ext == "xlsx":
                _update(job_id, "Downloading XLSX (buffering required for ZIP format)...")
                track_memory_usage("Before XLSX download")
                xlsx_bytes = data_client.download_blob().readall()
                track_memory_usage(f"After XLSX download ({len(xlsx_bytes)/1024/1024:.1f} MB)")
                chunk_iter = _iter_xlsx_blob_chunks(xlsx_bytes, data_sheet_idx, DEFAULT_BATCH_SIZE)
            else:
                chunk_iter = _iter_txt_blob_chunks(data_client, source_encoding, DEFAULT_BATCH_SIZE)

            for chunk_df in chunk_iter:
                mapped_df = _apply_mapping_polars(chunk_df, mapping)
                del chunk_df

                result = append_batch_to_azure_blob(
                    batch_data=mapped_df,
                    connection_string=global_config.AZURE_BLOB_STRING,
                    container_name=CONTAINER_NAME,
                    blob_name=output_blob_name,
                    create_if_not_exists=is_first,
                    separator=TARGET_SEPARATOR,
                    include_header=is_first,
                    log_progress=False,
                    blob_service_client=blob_service,  # reuse open client — avoids per-batch SSL handshake
                )
                if not result:
                    raise ValueError(f"Failed to write batch at row {total_rows}")

                total_rows += len(mapped_df)
                is_first    = False
                del mapped_df

                # Strategic gc.collect() only at progress intervals (not every batch)
                if total_rows % PROGRESS_INTERVAL_ROWS == 0:
                    gc.collect()
                    _update(job_id, f"Converted {total_rows:,} rows so far...")
                    track_memory_usage(f"Progress: {total_rows} rows")

            if xlsx_bytes is not None:
                del xlsx_bytes

            # Clear mapping dict after all processing is done
            del mapping
            gc.collect()

            track_memory_usage(f"Conversion complete: {total_rows} rows")

            # ── 6. Mark completed ─────────────────────────────────────────────
            job_store.update_one({"job_id": job_id}, {
                "status": "Completed",
                "message": f"Conversion complete. {total_rows:,} rows → pipe-delimited UTF-8.",
                "file_id": unique_id,
                "file_name": output_blob_name,
                "output_blob_name": output_blob_name,
                "row_count": total_rows,
                "sharepoint_url": None,   # placeholder for SharePoint integration
                "updated_at": datetime.now(),
            })
            logger.info(f"Job {job_id} complete: {total_rows} rows → {output_blob_name}")

    except Exception as e:
        msg = f"Conversion failed: {str(e)}"
        logger.error(f"{msg}\n{traceback.format_exc()}")
        job_store.update_one({"job_id": job_id}, {
            "status": "Failed", "message": msg,
            "error": str(e), "updated_at": datetime.now(),
        })
    finally:
        gc.collect()
        _trim_memory()
        track_memory_usage("After conversion cleanup")


def _update(job_id: str, message: str):
    """Shorthand job status message update."""
    job_store.update_one({"job_id": job_id}, {"message": message, "updated_at": datetime.now()})


def _trim_memory():
    """
    On Linux (AKS), return freed heap pages back to the OS so that RSS reported
    by psutil/kubectl actually drops after gc.collect().  No-op on Windows/macOS.
    """
    if platform.system() == "Linux":
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass


# ── Encoding detection ────────────────────────────────────────────────────────

async def _detect_encoding(blob_client) -> str:
    """Sample first 32KB to detect file encoding (reduced for memory efficiency)."""
    try:
        raw  = blob_client.download_blob(offset=0, length=32768).readall()
        res  = chardet.detect(raw)
        enc  = res.get("encoding", "utf-8")
        conf = res.get("confidence", 0)
        del raw  # Explicitly release sample
        logger.info(f"Encoding detected: {enc} (confidence {conf:.0%})")
        return enc if conf >= 0.5 else "utf-8"
    except Exception as e:
        logger.warning(f"Encoding detection failed: {e}, defaulting utf-8")
        return "utf-8"

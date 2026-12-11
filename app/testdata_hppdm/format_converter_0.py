import gc
import uuid
import logging
import asyncio
import traceback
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
    mapping_sheet_idx:   int = 0          # Tab1 = sheet index 0
    mapping_source_col:  int = 5          # Col F (1-based) = Standard Trigger File
    mapping_target_col:  int = 4         # Col E (1-based) = NV Provider Directory File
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
    source_col_idx: int,   # 1-based
    target_col_idx: int,   # 1-based
) -> Dict:
    """
    Read the mapping workbook (small, already in memory as bytes).

    Returns:
        {
            "rename":  { source_col_name: target_col_name, ... },   # 1-to-1 only
            "order":   [ target_col_name, ... ],                     # target column order
            "multi":   { source_col_name: [target_col_name, ...] },  # 1-to-many
        }

    Notes:
    - Some source fields map to the SAME target (e.g. multiple name parts → ProviderName).
    - Some target cells contain multiple targets separated by newlines (e.g. Language1\nLanguage2).
    - Rows where target is None/empty are skipped.
    """
    wb = openpyxl.load_workbook(BytesIO(excel_bytes), read_only=True, data_only=True)
    ws = wb.worksheets[mapping_sheet_idx]

    rename: Dict[str, str]       = {}
    multi:  Dict[str, List[str]] = {}
    order:  List[str]            = []
    seen_targets = set()

    for row in ws.iter_rows(
        min_row=2,
        min_col=min(source_col_idx, target_col_idx),
        max_col=max(source_col_idx, target_col_idx),
        values_only=True,
    ):
        offset  = min(source_col_idx, target_col_idx) - 1
        src_val = row[source_col_idx - 1 - offset]
        tgt_val = row[target_col_idx - 1 - offset]

        if not src_val or not tgt_val:
            continue

        src     = str(src_val).strip()
        targets = [t.strip() for t in str(tgt_val).split("\n") if t.strip()]

        multi[src] = targets
        if src not in rename:
            rename[src] = targets[0]

        for t in targets:
            if t not in seen_targets:
                order.append(t)
                seen_targets.add(t)

    wb.close()
    logger.info(f"Mapping loaded: {len(rename)} source fields → {len(order)} target columns")
    return {"rename": rename, "order": order, "multi": multi}


# ── Column mapping application (Polars) ─────────────────────────────────────

def _apply_mapping_polars(df: pl.DataFrame, mapping: Dict) -> pl.DataFrame:
    """
    Apply column mapping to a Polars DataFrame:
    1. Multi-source → single target: concat_str (e.g. name parts → ProviderName)
    2. Single-source → multi-target: each target gets same value
    3. Rename remaining 1-to-1 source cols
    4. Add empty string cols for any missing targets
    5. select() only the ordered target columns
    """
    rename_map   = mapping["rename"]
    multi_map    = mapping["multi"]
    target_order = mapping["order"]
    existing_cols = set(df.columns)

    target_to_sources: Dict[str, List[str]] = {}
    for src, targets in multi_map.items():
        for t in targets:
            target_to_sources.setdefault(t, []).append(src)

    exprs: list = []
    handled_sources: set = set()

    for target, sources in target_to_sources.items():
        present = [s for s in sources if s in existing_cols]
        if not present:
            exprs.append(pl.lit("").cast(pl.Utf8).alias(target))
            continue

        if len(present) == 1 and len(sources) == 1:
            continue  # simple 1-to-1, handled by rename below

        concat_expr = pl.concat_str(
            [pl.col(s).fill_null("").cast(pl.Utf8) for s in present],
            separator=" ",
            ignore_nulls=True,
        ).str.strip_chars().alias(target)
        exprs.append(concat_expr)
        handled_sources.update(present)

    if exprs:
        df = df.with_columns(exprs)

    simple_rename = {
        src: tgt
        for src, tgt in rename_map.items()
        if src in existing_cols and src not in handled_sources
    }
    if simple_rename:
        df = df.rename(simple_rename)

    present_now = set(df.columns)
    missing = [t for t in target_order if t not in present_now]
    if missing:
        df = df.with_columns([pl.lit("").cast(pl.Utf8).alias(c) for c in missing])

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
    download = blob_client.download_blob()
    buffer   = BytesIO()
    for chunk in download.chunks():
        buffer.write(chunk)
        del chunk
    buffer.seek(0)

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

    headers = [
        str(c).strip() if c is not None else f"col_{i}"
        for i, c in enumerate(next(rows_iter))
    ]

    batch: List[tuple] = []
    for row in rows_iter:
        batch.append(tuple("" if v is None else str(v) for v in row))
        if len(batch) >= batch_size:
            yield _rows_to_polars(headers, batch)
            batch.clear()
            gc.collect()

    if batch:
        yield _rows_to_polars(headers, batch)

    wb.close()


def _rows_to_polars(headers: List[str], rows: List[tuple]) -> pl.DataFrame:
    """Convert list of row tuples → Polars DataFrame (all Utf8)."""
    col_data = {
        h: [row[i] if i < len(row) else "" for row in rows]
        for i, h in enumerate(headers)
    }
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

        blob_service     = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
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

        blob_service = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        blob_client  = blob_service.get_blob_client(container=CONTAINER_NAME, blob=blob_name)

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
        # Load data job
        job = job_store.find_one({"job_id": request.job_id})
        if not job:
            raise HTTPException(status_code=404, detail=f"Job {request.job_id} not found")
        if job.get("status") not in ("Uploaded", "Failed"):
            raise HTTPException(status_code=400,
                detail=f"Job is '{job.get('status')}'. Must be 'Uploaded' to convert.")

        # ── Resolve mapping blob dynamically ──────────────────────────
        mapping_job_id = job.get("mapping_job_id")
        if not mapping_job_id:
            raise HTTPException(status_code=400,
                detail="No mapping file linked to this job. "
                       "Re-upload data file with mapping_job_id.")

        mapping_job = job_store.find_one({"job_id": mapping_job_id})
        if not mapping_job:
            raise HTTPException(status_code=404,
                detail=f"Mapping job {mapping_job_id} not found.")
        if mapping_job.get("status") != "Uploaded":
            raise HTTPException(status_code=400,
                detail=f"Mapping file not ready. Status: {mapping_job.get('status')}. "
                       f"Confirm mapping upload first.")

        mapping_blob_name = mapping_job.get("blob_name")
        if not mapping_blob_name:
            raise HTTPException(status_code=400,
                detail="Mapping job has no blob_name.")

        logger.info(f"Resolved mapping blob: {mapping_blob_name}")
        # ─────────────────────────────────────────────────────────────

        job_store.update_one({"job_id": request.job_id}, {
            "status": "Processing",
            "message": f"Starting conversion with mapping: {mapping_blob_name}...",
            "updated_at": datetime.now(),
        })

        asyncio.create_task(_process_file_conversion(
            job_id=request.job_id,
            blob_name=job["blob_name"],
            source_encoding=request.source_encoding or "auto",
            mapping_blob_name=mapping_blob_name,        # ← resolved dynamically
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
            message=f"Conversion started using mapping: {mapping_blob_name}",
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

        blob_service = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        blob_client  = blob_service.get_blob_client(container=CONTAINER_NAME, blob=blob_name)

        try:
            props      = blob_client.get_blob_properties()
            total_size = props.size
        except Exception:
            raise HTTPException(status_code=404, detail=f"Output blob not found: {blob_name}")

        def stream_blob():
            for chunk in blob_client.download_blob().chunks():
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
    mapping_source_col: int,
    mapping_target_col: int,
    data_sheet_idx: int,
    original_filename: str,
    issue_key: str,
):
    try:
        track_memory_usage(f"Start conversion job={job_id}")
        blob_service = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)

        # ── 1. Load mapping workbook (small, full read is OK) ─────────────
        _update(job_id, "Loading mapping file...")
        mapping_client = blob_service.get_blob_client(container=CONTAINER_NAME, blob=mapping_blob_name)
        mapping_bytes  = mapping_client.download_blob().readall()
        mapping        = _load_mapping_from_excel(
            mapping_bytes, mapping_sheet_idx, mapping_source_col, mapping_target_col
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
                log_progress=True,
            )
            if not result:
                raise ValueError(f"Failed to write batch at row {total_rows}")

            total_rows += len(mapped_df)
            is_first    = False
            del mapped_df
            gc.collect()

            if total_rows % PROGRESS_INTERVAL_ROWS == 0:
                _update(job_id, f"Converted {total_rows:,} rows so far...")
                track_memory_usage(f"Progress: {total_rows} rows")

        if xlsx_bytes is not None:
            del xlsx_bytes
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
        track_memory_usage("After conversion cleanup")


def _update(job_id: str, message: str):
    """Shorthand job status message update."""
    job_store.update_one({"job_id": job_id}, {"message": message, "updated_at": datetime.now()})


# ── Encoding detection ────────────────────────────────────────────────────────

async def _detect_encoding(blob_client) -> str:
    """Sample first 64KB to detect file encoding."""
    try:
        raw  = blob_client.download_blob(offset=0, length=65536).readall()
        res  = chardet.detect(raw)
        enc  = res.get("encoding", "utf-8")
        conf = res.get("confidence", 0)
        logger.info(f"Encoding detected: {enc} (confidence {conf:.0%})")
        return enc if conf >= 0.5 else "utf-8"
    except Exception as e:
        logger.warning(f"Encoding detection failed: {e}, defaulting utf-8")
        return "utf-8"

import json
import os
import uuid
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def load_env_file() -> None:
    env_path = Path(__file__).with_name(".env")
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def env_first(*names: str, default: str = "") -> str:
    for name in names:
        value = os.environ.get(name)
        if value:
            return value.strip()
    return default


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def chunk_text(text: str, max_chars: int = 3500) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return []
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for paragraph in clean.splitlines():
        part = paragraph.strip()
        if not part:
            continue
        if current and current_len + len(part) + 1 > max_chars:
            chunks.append("\n".join(current))
            current = []
            current_len = 0
        if len(part) > max_chars:
            if current:
                chunks.append("\n".join(current))
                current = []
                current_len = 0
            chunks.extend(part[i:i + max_chars] for i in range(0, len(part), max_chars))
            continue
        current.append(part)
        current_len += len(part) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks


# def cosmos_config() -> dict[str, str]:
#     load_env_file()
#     return {
#         "connection_string": env_first(
#             "MONGODB_CONNECTION_STRING",
#             "COSMOS_MONGO_CONNECTION_STRING",
#             "AZURE_COSMOS_MONGODB_CONNECTION_STRING",
#             "mongoDB_ConnectionString",
#             "mongoDB_connectionString",
#         ),
#         "database": env_first("MONGODB_DATABASE", "COSMOS_MONGO_DATABASE", "mongoDB_Database"),
#         "collection": env_first("MONGODB_COLLECTION", "COSMOS_MONGO_COLLECTION", "mongoDB_collection", default="cmat_documents"),
#     }
def cosmos_config() -> dict[str, str]:
    load_env_file()

    return {
        "connection_string": env_first(
            "CMAT_MONGODB_CONNECTION_STRING",
            "MONGODB_CONNECTION_STRING",
            "COSMOS_MONGO_CONNECTION_STRING",
            "AZURE_COSMOS_MONGODB_CONNECTION_STRING",
            "AZURE_COSMOS_STRING",
            "mongoDB_ConnectionString",
            "mongoDB_connectionString",
        ),
        "database": env_first(
            "CMAT_MONGODB_DATABASE",
            "MONGODB_DATABASE",
            "COSMOS_MONGO_DATABASE",
            "MONGODB_DB_NAME",
            "mongoDB_Database",
        ),
        "collection": env_first(
            "CMAT_MONGODB_COLLECTION",
            "MONGODB_COLLECTION",
            "COSMOS_MONGO_COLLECTION",
            "mongoDB_collection",
            default="cmat_documents",
        ),
    }

# def search_config() -> dict[str, str]:
#     load_env_file()
#     return {
#         "endpoint": env_first("AZURE_SEARCH_ENDPOINT", "SEARCH_ENDPOINT", "endpoint").rstrip("/"),
#         "key": env_first("AZURE_SEARCH_KEY", "SEARCH_KEY", "key"),
#         "index_name": env_first("AZURE_SEARCH_INDEX_NAME", "SEARCH_INDEX_NAME", "index_name"),
#     }
def search_config() -> dict[str, str]:
    load_env_file()

    return {
        "endpoint": env_first(
            "CMAT_AZURE_SEARCH_ENDPOINT",
            "AZURE_SEARCH_ENDPOINT",
            "SEARCH_ENDPOINT",
            "endpoint",
        ).rstrip("/"),
        "key": env_first(
            "CMAT_AZURE_SEARCH_KEY",
            "AZURE_SEARCH_KEY",
            "SEARCH_KEY",
            "key",
        ),
        "index_name": env_first(
            "CMAT_AZURE_SEARCH_INDEX_NAME",
            "AZURE_SEARCH_INDEX_NAME",
            "SEARCH_INDEX_NAME",
            "index_name",
        ),
    }

def storage_status() -> dict[str, bool]:
    cosmos = cosmos_config()
    search = search_config()
    return {
        "cosmosConfigured": bool(cosmos["connection_string"] and cosmos["database"] and cosmos["collection"]),
        "searchConfigured": bool(search["endpoint"] and search["key"] and search["index_name"]),
    }


def insert_cosmos_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    cfg = cosmos_config()
    if not (cfg["connection_string"] and cfg["database"] and cfg["collection"]):
        return {"enabled": False, "inserted": 0}
    try:
        from pymongo import MongoClient
    except ImportError as exc:
        return {"enabled": True, "inserted": 0, "warning": f"pymongo is not installed: {exc}"}
    timeout_ms = int(env_first("COSMOS_MONGO_TIMEOUT_MS", "MONGODB_TIMEOUT_MS", default="3000") or "3000")
    client = MongoClient(
        cfg["connection_string"],
        serverSelectionTimeoutMS=timeout_ms,
        connectTimeoutMS=timeout_ms,
        socketTimeoutMS=timeout_ms,
    )
    try:
        collection = client[cfg["database"]][cfg["collection"]]
        if not records:
            return {"enabled": True, "inserted": 0}
        result = collection.insert_many(records, ordered=False)
        return {"enabled": True, "inserted": len(result.inserted_ids)}
    except Exception as exc:
        return {"enabled": True, "inserted": 0, "warning": f"Cosmos Mongo persistence failed: {exc}"}


def index_search_chunks(chunks: list[dict[str, Any]]) -> dict[str, Any]:
    cfg = search_config()
    if not (cfg["endpoint"] and cfg["key"] and cfg["index_name"]):
        return {"enabled": False, "indexed": 0}
    if not chunks:
        return {"enabled": True, "indexed": 0}
    url = f"{cfg['endpoint']}/indexes/{cfg['index_name']}/docs/index?api-version=2023-11-01"
    payload = {"value": [{"@search.action": "mergeOrUpload", **chunk} for chunk in chunks]}
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "api-key": cfg["key"]},
        method="POST",
    )
    try:
        timeout_seconds = int(env_first("AZURE_SEARCH_TIMEOUT_SECONDS", "SEARCH_TIMEOUT_SECONDS", default="5") or "5")
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return {"enabled": True, "indexed": 0, "warning": f"Azure AI Search indexing failed with HTTP {exc.code}."}
    except Exception as exc:
        return {"enabled": True, "indexed": 0, "warning": f"Azure AI Search indexing failed: {exc}"}
    results = body.get("value") or []
    succeeded = sum(1 for item in results if item.get("succeeded"))
    return {"enabled": True, "indexed": succeeded or len(chunks)}


def persist_document_artifacts(
    *,
    raw_text: str,
    file_names: list[str],
    errors: list[str] | None = None,
    profile: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    source_type: str = "uploaded-document",
) -> dict[str, Any]:
    status = storage_status()
    if not status["cosmosConfigured"] and not status["searchConfigured"]:
        return {"enabled": False}

    document_id = str(uuid.uuid4())
    created_at = utc_now_iso()
    chunks = chunk_text(raw_text)
    metadata = {
        "documentId": document_id,
        "type": "document",
        "sourceType": source_type,
        "fileNames": file_names,
        "textLength": len(raw_text or ""),
        "chunkCount": len(chunks),
        "profile": profile or {},
        "errors": errors or [],
        "warnings": warnings or [],
        "createdAt": created_at,
    }
    chunk_records = [
        {
            "documentId": document_id,
            "type": "document_chunk",
            "chunkId": f"{document_id}-{index}",
            "sourceType": source_type,
            "fileNames": file_names,
            "chunkText": chunk,
            "createdAt": created_at,
        }
        for index, chunk in enumerate(chunks)
    ]
    cosmos_result = insert_cosmos_records([metadata, *chunk_records])
    search_docs = [
        {
            "id": record["chunkId"].replace("-", "_"),
            "documentId": document_id,
            "chunkId": record["chunkId"],
            "sourceType": source_type,
            "fileNames": ", ".join(file_names),
            "chunkText": record["chunkText"],
            "createdAt": created_at,
        }
        for record in chunk_records
    ]
    search_result = index_search_chunks(search_docs)
    result = {
        "enabled": True,
        "documentId": document_id,
        "chunkCount": len(chunks),
        "cosmos": cosmos_result,
        "search": search_result,
    }
    warnings_out = [value for value in (cosmos_result.get("warning"), search_result.get("warning")) if value]
    if warnings_out:
        result["warnings"] = warnings_out
    return result

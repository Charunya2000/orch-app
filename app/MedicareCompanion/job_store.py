"""
BackgroundJob store — MongoDB CRUD for agentic job tracking
────────────────────────────────────────────────────────────
The job document (and its `id`) are created by the FRONTEND; this service only
populates an existing job. Each document follows this shape:

    {
      "type":       "BackgroundJob",
      "id":         "job-<uuid>",
      "jobType":    "UserPrompt_<smartNoteId>",
      "status":     "PROCESSING | INDEXING | COMPLETE | ERROR | CANCELED",
      "messages":   [ { "content": "...", "timestamp": "...Z" }, … ],
      "result":     null | { … },
      "error":      null | { "code": "...", "message": "..." },
      "createdAt":  ISO-8601,
      "updatedAt":  ISO-8601,
      "createdBy":  "<sessionId>",   # the caller's session id (NOT the nuid)
      "updatedBy":  "<agent name>",
      "app":        "SmartNotes",
      "nuid":       "<nuid>",        # user's NUID, added for audit search
      "prompt":     "<prompt>"       # user's original question, for audit export
    }

The final message appended on completion carries the generated answer as its
`content` with the newest `timestamp` — that is the entry the frontend reads
the final response from. The full answer is ALSO written to `result.response`
(and `status` set to `COMPLETE`) so the existing audit / daily-report tools,
which read `result.response`, `prompt`, `nuid`, etc., keep working unchanged.

DB:         team-medicare-companion-db
Collection: user_collection  (shared with the ChatInteraction documents)

Background-job documents live in `user_collection` alongside the chat
interactions and are distinguished by `type == "BackgroundJob"` AND
`assistantName == "medicare-companion"`. Every job operation is scoped by
`assistantName` (plus `type` on the broad audit scans) so it never collides
with a ChatInteraction. NOTE: this intentionally breaks the historical audit
tool, which read the old `background_processing` collection.

Note: `createdBy`/`updatedBy` have always held the caller's `sessionId` (a
GUID), not the user's NUID — that's a separate identifier the API has always
accepted (`payload.nuid`) but never persisted here until the `nuid` field
was added below. `createdBy` is left as-is (session audit trail) to avoid
breaking anything that depends on it; `nuid` is purely additive.
"""

import uuid
import logging
from datetime import datetime, timezone
from typing import Optional

import certifi
from pymongo import MongoClient

from app.config import Config

_cfg = Config()
_DB_NAME = "team-medicare-companion-db"
# Background-job documents now live in the SAME collection as the chat
# interactions (user_collection), scoped by type + assistantName. (Previously a
# separate `background_processing` collection — switching intentionally breaks
# the historical audit tool that read that old collection.)
_COLLECTION = "user_collection"
_USER_COLLECTION = "user_collection"

# Every background-job document is distinguished from the ChatInteraction docs
# that share user_collection by `type == "BackgroundJob"`. The frontend creates
# the job doc with just `id` + `type`, so lookups match on those two fields.
# `assistantName` is NOT part of the match (the frontend doesn't set it); the
# backend stamps it onto the doc on its first write so the audit / daily-report
# scans can still scope by it.
_ASSISTANT_NAME = "medicare-companion"
_JOB_TYPE = "BackgroundJob"


def _job_match(job_id: str) -> dict:
    """Match filter for a single background job: id scoped by BackgroundJob type.

    `type == "BackgroundJob"` is what separates these frontend-created job docs
    from the ChatInteraction documents that live in the same collection. We do
    NOT match on `assistantName` here because the frontend creates the doc with
    only `id` + `type`; the backend back-fills `assistantName` on its writes.
    """
    return {"id": job_id, "type": _JOB_TYPE}

# Upper bound on how many matching docs search_jobs() pulls before sorting
# client-side (see note in search_jobs — server-side sort on createdAt isn't
# supported by this Cosmos DB account's indexing policy).
_MAX_SCAN = 2000

# ── MongoDB connection (lazy singleton) ──────────────────────────────────────

_client: Optional[MongoClient] = None
_collection = None
_user_collection = None


def _created_sort_key(doc: dict) -> str:
    """Normalise `createdAt` into a comparable string for client-side sorting.

    Documents in user_collection carry `createdAt` in MIXED types: the backend
    writes ISO strings (via `_now_iso`/`_now_z`), some docs store it as a BSON
    `datetime`, and frontend-created job docs may omit it entirely (None).
    Sorting those raw values together raises
    `TypeError: '<' not supported between 'datetime' and 'str'`, which used to
    bubble into the `except` in search_jobs/daily_report_jobs and return an
    EMPTY result set (the audit tool then showed nothing). Coercing every value
    to a string keeps the sort total-order-safe regardless of stored type.
    """
    v = doc.get("createdAt")
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.isoformat()
    return str(v)


def _get_collection():
    """Return the user_collection (background-job read/write), connecting lazily."""
    global _client, _collection
    if _collection is not None:
        return _collection

    conn_str = _cfg.AZURE_COSMOS_STRING
    if not conn_str:
        logging.warning("AZURE_COSMOS_STRING is empty — job_store will be no-op")
        return None

    try:
        _client = MongoClient(conn_str, tlsCAFile=certifi.where())
        _collection = _client[_DB_NAME][_COLLECTION]
        logging.info(f"job_store: connected to {_DB_NAME}.{_COLLECTION}")
        return _collection
    except Exception as e:
        logging.exception(f"job_store: MongoDB connection failed: {e}")
        return None


# ── Helpers ──────────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _now_z() -> str:
    """UTC timestamp in the frontend's expected format, e.g. 2026-04-11T00:15:45.657Z.

    Same instant as `_now_iso()` but with the trailing `+00:00` rendered as `Z`
    to match the `{ "content": ..., "timestamp": "...Z" }` message shape the
    frontend reads."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ── CRUD operations ─────────────────────────────────────────────────────────

def create_job(
    smartNoteId: str = "unknown",
    created_by: str = "anonymous",
    app_name: str = "SmartNotes",
    nuid: str = "",
    prompt: str = "",
) -> dict:
    """Insert a new BackgroundJob document.  Returns the full doc."""
    now = _now_iso()
    doc = {
        "type": _JOB_TYPE,
        "id": f"job-{uuid.uuid4()}",
        "jobType": f"UserPrompt_{smartNoteId}",
        "status": "pending",
        "messages": [],
        "result": None,
        "error": None,
        "createdAt": now,
        "updatedAt": now,
        "createdBy": created_by,
        "updatedBy": created_by,
        "app": app_name,
        "assistantName": _ASSISTANT_NAME,
        "nuid": nuid,
        "prompt": prompt,
    }

    coll = _get_collection()
    if coll is not None:
        coll.insert_one(doc)
        logging.info(f"job_store: created {doc['id']}")
    else:
        logging.info(f"job_store (no-op): created {doc['id']} in memory only")

    # Remove Mongo's internal _id so the dict is JSON-serialisable
    doc.pop("_id", None)
    return doc


def add_message(job_id: str, text: str, updated_by: str = "medicare-companion-agent") -> dict:
    """
    Append a progress message to an existing (caller-created) job.

    Messages follow the frontend shape `{ "content": <text>, "timestamp": <ISO-Z> }`
    and the job is moved to the `PROCESSING` status while steps stream in.
    Returns the message dict that was appended.
    """
    now = _now_z()
    coll = _get_collection()

    msg = {"content": text, "timestamp": now}

    if coll is not None:
        coll.update_one(
            _job_match(job_id),
            {
                "$push": {"messages": msg},
                "$set": {
                    "status": "PROCESSING",
                    "assistantName": _ASSISTANT_NAME,
                    "updatedAt": now,
                    "updatedBy": updated_by,
                },
            },
        )

    logging.info(f"job_store: [{job_id}] — {text}")
    return msg


def complete_job(job_id: str, result: dict, updated_by: str = "medicare-companion-agent"):
    """Mark a job COMPLETE and push the final answer as the latest message.

    Two things happen here, and both matter:

    1. The generated answer (`result["response"]`) is appended as the LAST
       message in `messages` with the newest timestamp — this is the entry the
       frontend reads the final content from.
    2. The full `result` payload (response, mrn_detected, member_data_attached,
       …) is still written to the top-level `result` field, and `status` is set
       to `COMPLETE`, so the existing audit / daily-report tools that read
       `result.response` keep working unchanged.
    """
    now = _now_z()
    coll = _get_collection()
    final_message = result.get("response") if isinstance(result, dict) else None
    if coll is not None:
        update: dict = {
            "$set": {
                "status": "COMPLETE",
                "result": result,
                "assistantName": _ASSISTANT_NAME,
                "updatedAt": now,
                "updatedBy": updated_by,
            },
        }
        # Append the final answer as the newest message so the frontend can pull
        # the response content from the last element of `messages`.
        if final_message:
            update["$push"] = {"messages": {"content": final_message, "timestamp": now}}
        coll.update_one(_job_match(job_id), update)
    logging.info(f"job_store: [{job_id}] COMPLETE")


def fail_job(
    job_id: str,
    code: str,
    message: str,
    updated_by: str = "medicare-companion-agent",
    public_message: Optional[str] = None,
):
    """Mark a job as ERROR, recording the error payload and a final message.

    `status` is set to `ERROR` (frontend job-status vocabulary).

    Two audiences, two levels of detail:
    - `message` is the detailed internal error text (exception string, token-
      limit notice, etc.). It is stored in the structured top-level `error`
      field for the team / audit / daily-report tools, but is NEVER pushed to
      the user-visible `messages` array.
    - `public_message` is the generic, user-safe text appended to `messages`
      (the stream the frontend displays). It must contain NO internal error
      detail, system/DB names, or PII/PHI. Defaults to a generic failure notice
      when the caller doesn't supply one.
    """
    now = _now_z()
    coll = _get_collection()
    safe_message = public_message or "We ran into a problem completing your request."
    if coll is not None:
        coll.update_one(
            _job_match(job_id),
            {
                "$set": {
                    "status": "ERROR",
                    "error": {"code": code, "message": message},
                    "assistantName": _ASSISTANT_NAME,
                    "updatedAt": now,
                    "updatedBy": updated_by,
                },
                "$push": {"messages": {"content": safe_message, "timestamp": now}},
            },
        )
    logging.info(f"job_store: [{job_id}] ERROR — {code}: {message}")


def get_job(job_id: str) -> Optional[dict]:
    """Retrieve a job document by its id."""
    coll = _get_collection()
    if coll is None:
        return None
    doc = coll.find_one(_job_match(job_id))
    if doc:
        doc.pop("_id", None)
    return doc


def ensure_audit_fields(
    job_id: str,
    prompt: Optional[str] = None,
    nuid: Optional[str] = None,
) -> None:
    """Guarantee the audit-tool fields exist on a caller-created job.

    The job document (and its id) are now created by the FRONTEND, so the
    fields the audit / daily-report tools read (`prompt`, `nuid`) might not be
    present. This back-fills them from what this service received, WITHOUT
    creating the document (no upsert) and without touching `createdAt`,
    `status`, `result`, or `messages`. It is a targeted `$set` of only the
    provided values, so anything the frontend already wrote is left intact.
    """
    coll = _get_collection()
    if coll is None:
        return
    # Always stamp assistantName so the audit / daily-report scans (which scope
    # by assistantName) can find this frontend-created job.
    set_fields: dict = {"assistantName": _ASSISTANT_NAME}
    if prompt is not None:
        set_fields["prompt"] = prompt
    if nuid is not None:
        set_fields["nuid"] = nuid
    if not set_fields:
        return
    coll.update_one(_job_match(job_id), {"$set": set_fields})


def search_jobs(
    mrn: Optional[str] = None,
    nuid: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """
    Search background_processing jobs for audit purposes. All filters are
    optional and combine with AND logic:

    - mrn: matched against `result.mrn_detected` — the MRN/MBI that was
      actually resolved and used for the request (whichever identifier the
      caller supplied, MRN or MBI, ends up here — see router.py's MRN/MBI
      resolution logic).
    - nuid: matched against the top-level `nuid` field. Only present on jobs
      created after this field was added — older jobs won't match.
    - start_date / end_date: "YYYY-MM-DD" (or a full ISO timestamp),
      inclusive, filtered against `createdAt`.

    Returns {"total_count", "limit", "offset", "results"}.
    """
    coll = _get_collection()
    if coll is None:
        return {"total_count": 0, "limit": limit, "offset": offset, "results": []}

    query: dict = {"type": _JOB_TYPE, "assistantName": _ASSISTANT_NAME}

    if mrn:
        query["result.mrn_detected"] = mrn

    if nuid:
        query["nuid"] = nuid

    if start_date or end_date:
        created_range: dict = {}
        if start_date:
            created_range["$gte"] = (
                start_date if "T" in start_date else f"{start_date}T00:00:00.000+00:00"
            )
        if end_date:
            created_range["$lte"] = (
                end_date if "T" in end_date else f"{end_date}T23:59:59.999+00:00"
            )
        query["createdAt"] = created_range

    safe_limit = max(min(limit, 500), 1)
    safe_offset = max(offset, 0)

    try:
        total_count = coll.count_documents(query)

        # NOTE: this Cosmos DB account's indexing policy does not support
        # server-side `.sort()` on `createdAt` (it errors with "The index
        # path corresponding to the specified order-by item is excluded.",
        # confirmed even with an empty filter). So results are fetched
        # unsorted, then sorted/paginated in Python. `_MAX_SCAN` bounds how
        # many matching docs are pulled before sorting, to avoid scanning an
        # unbounded result set when the filter is broad.
        cursor = coll.find(query).limit(_MAX_SCAN)
        docs = []
        for doc in cursor:
            doc.pop("_id", None)
            docs.append(doc)

        docs.sort(key=_created_sort_key, reverse=True)
        results = docs[safe_offset:safe_offset + safe_limit]

        logging.info(
            f"job_store: search_jobs mrn={mrn!r} nuid={nuid!r} "
            f"start={start_date!r} end={end_date!r} -> {total_count} matches"
        )
        return {
            "total_count": total_count,
            "limit": safe_limit,
            "offset": safe_offset,
            "results": results,
        }
    except Exception as e:
        logging.exception(f"job_store: search_jobs failed: {e}")
        return {"total_count": 0, "limit": safe_limit, "offset": safe_offset, "results": []}


def daily_report_jobs(
    date: Optional[str] = None,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
) -> list[dict]:
    """
    Return ALL background_processing jobs whose `createdAt` falls within a
    single `date` or an inclusive [`from_date`, `to_date`] range. Used by the
    daily-report endpoints.

    Dates are "YYYY-MM-DD" (or a full ISO timestamp). Results are sorted by
    `createdAt` descending and bounded by `_MAX_SCAN` (same client-side sort
    rationale as `search_jobs` — this Cosmos account can't `.sort()` on
    `createdAt` server-side).
    """
    coll = _get_collection() 
    if coll is None:
        return []

    def _start_bound(d: str) -> str:
        return d if "T" in d else f"{d}T00:00:00.000+00:00"

    def _end_bound(d: str) -> str:
        return d if "T" in d else f"{d}T23:59:59.999+00:00"

    created_range: dict = {}
    if date:
        created_range["$gte"] = _start_bound(date)
        created_range["$lte"] = _end_bound(date)
    else:
        if from_date:
            created_range["$gte"] = _start_bound(from_date)
        if to_date:
            created_range["$lte"] = _end_bound(to_date)

    query: dict = {"type": _JOB_TYPE, "assistantName": _ASSISTANT_NAME}
    if created_range:
        query["createdAt"] = created_range

    try:
        cursor = coll.find(query).limit(_MAX_SCAN)
        docs = []
        for doc in cursor:
            doc.pop("_id", None)
            docs.append(doc)
        docs.sort(key=_created_sort_key, reverse=True)
        logging.info(
            f"job_store: daily_report_jobs date={date!r} from={from_date!r} "
            f"to={to_date!r} -> {len(docs)} jobs"
        )
        return docs
    except Exception as e:
        logging.exception(f"job_store: daily_report_jobs failed: {e}")
        return []


# ── user_collection (READ ONLY) ─────────────────────────────────────────────

def _get_user_collection():
    """Return the user_collection (read-only). Shares the same MongoClient."""
    global _client, _user_collection
    if _user_collection is not None:
        return _user_collection

    conn_str = _cfg.AZURE_COSMOS_STRING
    if not conn_str:
        logging.warning("AZURE_COSMOS_STRING is empty — user_collection unavailable")
        return None

    try:
        if _client is None:
            _client = MongoClient(conn_str, tlsCAFile=certifi.where())
        _user_collection = _client[_DB_NAME][_USER_COLLECTION]
        logging.info(f"job_store: connected to {_DB_NAME}.{_USER_COLLECTION} (read-only)")
        return _user_collection
    except Exception as e:
        logging.exception(f"job_store: user_collection connection failed: {e}")
        return None


def get_chat_history(smartNoteId: str) -> list[dict]:
    """
    READ-ONLY: Fetch all ChatInteraction documents for a given smartNoteId,
    ordered by createdAt ascending.

    Returns a list of dicts, each with 'prompt' and 'response' fields.
    """
    coll = _get_user_collection()
    if coll is None:
        return []

    try:
        cursor = coll.find(
            {
                "smartNoteId": smartNoteId,
                "type": "ChatInteraction",
                "isComplete": True,
            },
            {
                "_id": 0,
                "prompt": 1,
                "response": 1,
                "createdAt": 1,
            },
        ).sort("createdAt", 1)

        history = []
        for doc in cursor:
            if doc.get("prompt") and doc.get("response"):
                history.append({
                    "prompt": doc["prompt"],
                    "response": doc["response"],
                })

        logging.info(f"job_store: fetched {len(history)} chat turns for smartNoteId={smartNoteId}")
        return history

    except Exception as e:
        logging.exception(f"job_store: failed to read chat history: {e}")
        return []

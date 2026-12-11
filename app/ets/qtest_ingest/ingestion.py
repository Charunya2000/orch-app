"""
Main qTest ingestion engine.

Handles sync orchestration, MongoDB operations, and qTest API calls.
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

import requests
from pymongo import errors
from pymongo import MongoClient
from pymongo.collection import Collection
from pymongo.database import Database
from pymongo.operations import UpdateOne

from .config import IngestionConfig
from .models import (
    ModuleNode,
    ProjectMetadata,
    SyncResult,
    TestCase,
    TestCaseProperties,
    TestStep,
)

logger = logging.getLogger(__name__)

QTEST_REQUEST_MAX_RETRIES = 3
QTEST_REQUEST_BACKOFF_SECONDS = 1.5
COSMOS_WRITE_MAX_RETRIES = 5
COSMOS_WRITE_BACKOFF_SECONDS = 1.5
COSMOS_WRITE_CHUNK_SIZE = 50


class QTestIngestionEngine:
    """
    Production-grade qTest ingestion engine.
    
    Provides full import, incremental sync, and comprehensive error handling
    for syncing qTest projects into MongoDB.
    """

    def __init__(self, config: IngestionConfig) -> None:
        """Initialize ingestion engine with configuration.
        
        Args:
            config: IngestionConfig instance with all required settings
            
        Raises:
            ValueError: If required config values are missing
        """
        config.validate()
        
        self._config = config
        self._mongo = self._create_mongo_client(config.mongo_conn_str)
        self._db = self._mongo[config.db_name]
        self._session = requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"Bearer {config.qtest_token}",
                "Content-Type": "application/json",
            }
        )
        self._qtest_url = self._normalize_qtest_api_base(config.qtest_url)
        
        logger.info(
            f"QTestIngestionEngine initialized: db={config.db_name}, "
            f"collections={config.collections.to_dict()}"
        )

    @staticmethod
    def _normalize_qtest_api_base(raw_url: str) -> str:
        """Return qTest API v3 base URL without duplicating /api/v3."""
        base = (raw_url or "").strip().rstrip("/")
        if base.lower().endswith("/api/v3"):
            base = base[: -len("/api/v3")]
        return f"{base}/api/v3"

    @staticmethod
    def _create_mongo_client(conn_str: str) -> MongoClient:
        """Create Mongo client with certifi CA bundle when available."""
        kwargs: Dict[str, Any] = {}
        try:
            import certifi

            kwargs["tlsCAFile"] = certifi.where()
        except Exception:
            logger.debug("certifi not available; using default TLS trust store")

        return MongoClient(conn_str, **kwargs)

    @property
    def db(self) -> Database:
        """Get MongoDB database instance."""
        return self._db

    def close(self) -> None:
        """Close MongoDB and HTTP session connections."""
        self._session.close()
        self._mongo.close()
        logger.debug("Engine connections closed")

    @staticmethod
    def _add_partial_warning(partial_warnings: Optional[List[str]], message: str) -> None:
        """Append warning to per-project warning list while avoiding duplicates."""
        if partial_warnings is None:
            return
        if message not in partial_warnings:
            partial_warnings.append(message)

    def _delete_project_docs_batched(
        self,
        collection_name: str,
        project_id: int,
        *,
        id_field: str = "_id",
        batch_size: int = 200,
        max_retries: int = 5,
    ) -> int:
        """Delete project documents in batches with retry/backoff for Cosmos stability."""
        collection = self._db[collection_name]
        total_deleted = 0

        while True:
            ids = [
                doc[id_field]
                for doc in collection.find({"projectId": project_id}, {id_field: 1}).limit(batch_size)
            ]
            if not ids:
                break

            for attempt in range(1, max_retries + 1):
                try:
                    result = collection.delete_many({id_field: {"$in": ids}})
                    deleted = result.deleted_count or 0
                    total_deleted += deleted
                    break
                except (errors.WriteError, errors.ExecutionTimeout, errors.AutoReconnect) as exc:
                    if attempt >= max_retries:
                        raise
                    backoff_seconds = min(2.0 * attempt, 10.0)
                    logger.warning(
                        "Delete retry project=%s collection=%s attempt=%s/%s batch=%s err=%s",
                        project_id,
                        collection_name,
                        attempt,
                        max_retries,
                        len(ids),
                        exc,
                    )
                    time.sleep(backoff_seconds)

        return total_deleted

    def _cleanup_project_for_full_import(self, project_id: int) -> None:
        """Clean up existing project docs using batched deletes to avoid timeout."""
        collections = self._config.collections

        tc_deleted = self._delete_project_docs_batched(
            collections.testcases_detail,
            project_id,
            batch_size=200,
        )
        mod_deleted = self._delete_project_docs_batched(
            collections.modules_tree,
            project_id,
            batch_size=200,
        )
        proj_deleted = self._delete_project_docs_batched(
            collections.projects_meta,
            project_id,
            batch_size=50,
        )

        logger.info(
            "Full cleanup project=%s deleted: testcases=%s modules=%s projects=%s",
            project_id,
            tc_deleted,
            mod_deleted,
            proj_deleted,
        )

    def ensure_indexes(self) -> None:
        """Create production-grade indexes for query performance and uniqueness."""
        collections = self._config.collections
        
        testcases = self._db[collections.testcases_detail]
        modules = self._db[collections.modules_tree]
        projects = self._db[collections.projects_meta]

        # Test cases indexes
        testcases.create_index(
            [("projectId", 1), ("type", 1)],
            name="project_type_idx",
        )
        testcases.create_index(
            [("projectId", 1), ("moduleId", 1)],
            name="project_module_idx",
        )
        testcases.create_index(
            [("qtestId", 1), ("projectId", 1)],
            unique=True,
            name="qtest_project_unique_idx",
        )
        testcases.create_index(
            [("pid", 1), ("projectId", 1)],
            name="pid_project_idx",
        )
        testcases.create_index([("name", 1)], name="name_idx")

        # Modules indexes
        modules.create_index(
            [("qtestModuleId", 1), ("projectId", 1)],
            unique=True,
            name="module_project_unique_idx",
        )
        modules.create_index(
            [("projectId", 1), ("name", 1)],
            name="module_project_name_idx",
        )

        # Projects indexes
        projects.create_index(
            [("projectId", 1)],
            unique=True,
            name="project_unique_idx",
        )
        projects.create_index(
            [("updatedAt", 1)],
            name="updated_at_idx",
        )

        logger.info("MongoDB indexes ensured")

    # ============================================================================
    # API Request Helpers
    # ============================================================================

    def _request(
        self,
        method: str,
        path: str,
        *,
        project_id: Optional[int] = None,
        params: Optional[Dict[str, Any]] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Make authenticated qTest API request.
        
        Args:
            method: HTTP method (GET, POST, etc.)
            path: API endpoint path
            project_id: Optional project ID to scope the path
            params: Optional query parameters
            payload: Optional JSON payload
            
        Returns:
            Parsed JSON response
            
        Raises:
            requests.HTTPError: On non-2xx status codes
            requests.Timeout: On timeout
        """
        if project_id is None:
            url = f"{self._qtest_url}/{path.lstrip('/')}"
        else:
            url = f"{self._qtest_url}/projects/{project_id}/{path.lstrip('/')}"

        for attempt in range(1, QTEST_REQUEST_MAX_RETRIES + 1):
            try:
                response = self._session.request(
                    method,
                    url,
                    params=params,
                    json=payload,
                    timeout=self._config.request_timeout,
                )
                if response.status_code in {429, 500, 502, 503, 504}:
                    response.raise_for_status()
                response.raise_for_status()
                return response.json()
            except requests.exceptions.RequestException as exc:
                if attempt >= QTEST_REQUEST_MAX_RETRIES:
                    raise
                backoff = QTEST_REQUEST_BACKOFF_SECONDS * attempt
                logger.warning(
                    "qTest request retry method=%s url=%s attempt=%s/%s err=%s backoff=%.1fs",
                    method,
                    url,
                    attempt,
                    QTEST_REQUEST_MAX_RETRIES,
                    exc,
                    backoff,
                )
                time.sleep(backoff)

    def get_all_projects(self) -> List[Dict[str, Any]]:
        """Fetch all qTest projects."""
        data = self._request("GET", "projects")
        return data if isinstance(data, list) else []

    def fetch_modules_at_level(
        self,
        project_id: int,
        parent_id: Optional[int] = None,
        partial_warnings: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch modules at a specific hierarchy level."""
        params = {"parentId": parent_id} if parent_id is not None else None
        try:
            data = self._request("GET", "modules", project_id=project_id, params=params)
            return data if isinstance(data, list) else []
        except Exception as exc:
            warning = f"fetch_modules_at_level failed project={project_id} parent={parent_id} err={exc}"
            logger.warning(warning)
            self._add_partial_warning(partial_warnings, warning)
            return []

    def fetch_modules_for_project(
        self,
        project_id: int,
        partial_warnings: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Recursively fetch all modules for a project."""
        all_modules: List[Dict[str, Any]] = []

        def crawl(parent_id: Optional[int], level: int) -> None:
            modules = self.fetch_modules_at_level(project_id, parent_id, partial_warnings)
            if not modules:
                return
            for mod in modules:
                mod["_level"] = level
                all_modules.append(mod)
                crawl(mod.get("id"), level + 1)

        crawl(None, 1)
        return all_modules

    def fetch_testcases_for_module(
        self,
        project_id: int,
        module_id: int,
        *,
        page_size: Optional[int] = None,
        partial_warnings: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Paginate through test cases for a module."""
        if page_size is None:
            page_size = self._config.batch_size
            
        skip = 0
        all_items: List[Dict[str, Any]] = []

        while True:
            try:
                data = self._request(
                    "GET",
                    "test-cases",
                    project_id=project_id,
                    params={"parentId": module_id, "pageSize": page_size, "skip": skip},
                )
                items = data if isinstance(data, list) else []
                if not items:
                    break

                all_items.extend(items)
                if len(items) < page_size:
                    break
                skip += len(items)
            except Exception as exc:
                warning = (
                    f"fetch_testcases_for_module failed project={project_id} "
                    f"module={module_id} skip={skip} err={exc}"
                )
                logger.warning(warning)
                self._add_partial_warning(partial_warnings, warning)
                break

        return all_items

    def fetch_testcase_details_batch(
        self,
        project_id: int,
        testcase_ids: Sequence[int],
        *,
        batch_size: Optional[int] = None,
        partial_warnings: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch full test case details via search API in batches."""
        if batch_size is None:
            batch_size = self._config.batch_size
            
        all_details: List[Dict[str, Any]] = []

        for offset in range(0, len(testcase_ids), batch_size):
            id_batch = testcase_ids[offset : offset + batch_size]
            query = " OR ".join(f"'id' = '{tc_id}'" for tc_id in id_batch)
            page = 1

            while True:
                try:
                    payload = {
                        "object_type": "test-cases",
                        "fields": ["*"],
                        "query": query,
                        "page": page,
                        "page_size": batch_size,
                    }
                    data = self._request("POST", "search", project_id=project_id, payload=payload)
                    items = (data or {}).get("items") or []
                    if not items:
                        break
                    all_details.extend(items)
                    if len(items) < batch_size:
                        break
                    page += 1
                except Exception as exc:
                    warning = (
                        f"fetch_testcase_details_batch failed project={project_id} "
                        f"offset={offset} page={page} err={exc}"
                    )
                    logger.warning(warning)
                    self._add_partial_warning(partial_warnings, warning)
                    break

        return all_details

    # ============================================================================
    # Data Normalization Helpers
    # ============================================================================

    @staticmethod
    def extract_properties(
        properties: Optional[List[Dict[str, Any]]]
    ) -> TestCaseProperties:
        """Extract structured properties from raw qTest properties list."""
        mapped = TestCaseProperties()

        if not properties:
            return mapped

        for prop in properties:
            field_name = prop.get("field_name", "")
            if field_name == "Status":
                mapped.status = prop.get("field_value_name", "")
            elif field_name == "Type":
                mapped.tc_type = prop.get("field_value_name", "")
            elif field_name == "Priority":
                mapped.priority = prop.get("field_value_name", "")
            elif field_name == "Automation":
                mapped.automation = prop.get("field_value_name", "")
            elif field_name == "Automation Content":
                mapped.automation_content = prop.get("field_value", "")
            elif field_name == "Automation Date":
                mapped.automation_date = prop.get("field_value", "")
            elif field_name == "Functionality":
                mapped.functionality = prop.get("field_value", "")
            elif field_name == "Market":
                mapped.market = prop.get("field_value_name", "")
            elif field_name == "Shared":
                mapped.shared = prop.get("field_value", "")

        return mapped

    @staticmethod
    def parse_test_steps(record: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Parse test steps from raw record."""
        out: List[Dict[str, Any]] = []
        for step in record.get("test_steps") or []:
            out.append(
                {
                    "id": step.get("id"),
                    "description": step.get("description", ""),
                    "order": step.get("order"),
                    "expected": step.get("expected", ""),
                    "plain_value_text": step.get("plain_value_text", ""),
                }
            )
        return out

    @staticmethod
    def to_int(value: Any) -> Optional[int]:
        """Convert value to integer, returning None on failure."""
        try:
            return int(value)
        except (ValueError, TypeError):
            return None

    def normalize_module_doc(
        self,
        project: Dict[str, Any],
        module: Dict[str, Any],
        timestamp: datetime,
    ) -> Dict[str, Any]:
        """Convert raw qTest module to MongoDB document."""
        node = ModuleNode(
            qtest_module_id=module.get("id") or 0,
            name=module.get("name") or "",
            order=module.get("order"),
            pid=module.get("pid"),
            created_date=module.get("created_date"),
            last_modified_date=module.get("last_modified_date"),
            parent_id=module.get("parent_id"),
            description=module.get("description") or "",
            level=module.get("_level", 1),
            project_id=project.get("id") or 0,
            project_name=project.get("name") or "",
            created_at=timestamp,
            updated_at=timestamp,
        )
        return node.to_dict()

    def normalize_testcase_doc(
        self,
        project: Dict[str, Any],
        record: Dict[str, Any],
        *,
        module_id: Optional[int],
        module_name: str,
        timestamp: datetime,
    ) -> Dict[str, Any]:
        """Convert raw qTest test case to MongoDB document."""
        props = self.extract_properties(record.get("properties"))
        
        tc = TestCase(
            qtest_id=record.get("id") or 0,
            name=record.get("name") or "",
            order=record.get("order"),
            pid=record.get("pid"),
            created_date=record.get("created_date"),
            last_modified_date=record.get("last_modified_date"),
            description=record.get("description") or "",
            precondition=record.get("precondition") or "",
            parent_id=record.get("parent_id"),
            module_id=module_id,
            module_name=module_name,
            project_id=project.get("id") or 0,
            project_name=project.get("name") or "",
            status=props.status,
            tc_type=props.tc_type,
            priority=props.priority,
            automation=props.automation,
            automation_content=props.automation_content,
            automation_date=props.automation_date,
            functionality=props.functionality,
            market=props.market,
            shared=props.shared,
            test_steps=self.parse_test_steps(record),
            created_at=timestamp,
            updated_at=timestamp,
        )
        return tc.to_dict()

    def normalize_project_doc(
        self,
        project: Dict[str, Any],
        test_case_count: int,
        module_count: int,
        timestamp: datetime,
    ) -> Dict[str, Any]:
        """Convert raw qTest project to MongoDB document."""
        meta = ProjectMetadata(
            project_id=project.get("id") or 0,
            name=project.get("name") or "",
            description=project.get("description") or "",
            test_case_count=test_case_count,
            module_count=module_count,
            created_at=timestamp,
            updated_at=timestamp,
        )
        return meta.to_dict()

    # ============================================================================
    # Sync Operations
    # ============================================================================

    def _bulk_write_with_retries(
        self,
        collection: Collection,
        operations: List[UpdateOne],
        *,
        chunk_size: int = COSMOS_WRITE_CHUNK_SIZE,
        max_retries: int = COSMOS_WRITE_MAX_RETRIES,
    ) -> Dict[str, int]:
        """Execute bulk upserts in chunks with retry/backoff for Cosmos reconnects."""
        totals = {"upserted": 0, "modified": 0, "matched": 0}
        for offset in range(0, len(operations), max(1, chunk_size)):
            chunk = operations[offset : offset + max(1, chunk_size)]
            for attempt in range(1, max_retries + 1):
                try:
                    result = collection.bulk_write(chunk, ordered=False)
                    totals["upserted"] += result.upserted_count or 0
                    totals["modified"] += result.modified_count or 0
                    totals["matched"] += result.matched_count or 0
                    break
                except (errors.AutoReconnect, errors.ExecutionTimeout, errors.NetworkTimeout) as exc:
                    if attempt >= max_retries:
                        raise
                    backoff = COSMOS_WRITE_BACKOFF_SECONDS * attempt
                    logger.warning(
                        "Cosmos bulk_write retry collection=%s offset=%s size=%s attempt=%s/%s err=%s backoff=%.1fs",
                        collection.name,
                        offset,
                        len(chunk),
                        attempt,
                        max_retries,
                        exc,
                        backoff,
                    )
                    time.sleep(backoff)
        return totals

    def process_and_insert_project(self, project: Dict[str, Any]) -> SyncResult:
        """Execute full import for a project."""
        start_time = time.time()
        timestamp = datetime.now(timezone.utc)
        project_id = project.get("id")
        project_name = project.get("name") or str(project_id)

        logger.info(f"Starting full import: project={project_name} (id={project_id})")
        partial_warnings: List[str] = []

        try:
            collections = self._config.collections
            
            # Fetch all modules
            modules = self.fetch_modules_for_project(project_id, partial_warnings)
            module_docs = [
                self.normalize_module_doc(project, mod, timestamp) for mod in modules
            ]
            module_name_by_id = {
                self.to_int(mod.get("id")): (mod.get("name") or "")
                for mod in modules
            }

            # Insert modules in batches
            module_count = 0
            if module_docs:
                for i in range(0, len(module_docs), 100):
                    batch = module_docs[i : i + 100]
                    result = self._db[collections.modules_tree].insert_many(
                        batch, ordered=False
                    )
                    module_count += len(result.inserted_ids)
                logger.debug(f"Inserted {module_count} modules for project {project_id}")

            # Fetch and insert test cases
            seen_qtest_ids: set = set()
            testcase_count = 0

            for mod in modules:
                mod_id = mod.get("id")
                list_items = self.fetch_testcases_for_module(
                    project_id,
                    mod_id,
                    partial_warnings=partial_warnings,
                )
                if not list_items:
                    continue

                # De-duplicate test cases
                unique = []
                for item in list_items:
                    qtest_id = self.to_int(item.get("id"))
                    if qtest_id is None or qtest_id in seen_qtest_ids:
                        continue
                    seen_qtest_ids.add(qtest_id)
                    unique.append(qtest_id)

                if not unique:
                    continue

                # Fetch details and normalize
                details = self.fetch_testcase_details_batch(
                    project_id,
                    unique,
                    partial_warnings=partial_warnings,
                )
                if not details:
                    continue

                batch = []
                for record in details:
                    parent_module = self.to_int(record.get("parent_id"))
                    batch.append(
                        self.normalize_testcase_doc(
                            project,
                            record,
                            module_id=(
                                parent_module
                                if parent_module is not None
                                else self.to_int(mod_id)
                            ),
                            module_name=module_name_by_id.get(
                                parent_module, mod.get("name") or ""
                            ),
                            timestamp=timestamp,
                        )
                    )

                # De-duplicate and upsert batch so a repeated qTest ID does not fail the full import.
                if batch:
                    deduped_by_qtest_id: Dict[int, Dict[str, Any]] = {}
                    for doc in batch:
                        qtest_id = self.to_int(doc.get("qtestId"))
                        if qtest_id is None:
                            continue
                        deduped_by_qtest_id[qtest_id] = doc

                    operations = [
                        UpdateOne(
                            {"qtestId": qtest_id, "projectId": project_id},
                            {"$set": doc},
                            upsert=True,
                        )
                        for qtest_id, doc in deduped_by_qtest_id.items()
                    ]
                    result_counts = self._bulk_write_with_retries(
                        self._db[collections.testcases_detail],
                        operations,
                    )
                    testcase_count += (
                        result_counts["upserted"]
                        + result_counts["modified"]
                        + result_counts["matched"]
                    )

            # Update project metadata
            project_doc = self.normalize_project_doc(
                project, testcase_count, module_count, timestamp
            )
            self._db[collections.projects_meta].insert_one(project_doc)

            duration = time.time() - start_time
            result = SyncResult(
                success=True,
                project_name=project_name,
                project_id=project_id,
                test_case_count=testcase_count,
                module_count=module_count,
                sync_type="full",
                duration_seconds=duration,
                partial=len(partial_warnings) > 0,
                warnings=partial_warnings,
            )
            logger.info(f"Full import completed: {result}")
            return result

        except Exception as exc:
            duration = time.time() - start_time
            logger.exception(f"Full import failed for project={project_name}")
            return SyncResult(
                success=False,
                project_name=project_name,
                project_id=project_id,
                sync_type="full",
                duration_seconds=duration,
                error=str(exc),
                partial=len(partial_warnings) > 0,
                warnings=partial_warnings,
            )

    def incremental_sync_project(
        self, project: Dict[str, Any], last_sync_date: datetime
    ) -> SyncResult:
        """Execute incremental sync for a project based on last modified date."""
        start_time = time.time()
        timestamp = datetime.now(timezone.utc)
        project_id = project.get("id")
        project_name = project.get("name") or str(project_id)

        logger.info(
            f"Starting incremental sync: project={project_name} "
            f"since={last_sync_date.isoformat()}"
        )
        partial_warnings: List[str] = []

        try:
            collections = self._config.collections
            
            iso_date = last_sync_date.astimezone(timezone.utc).isoformat()
            query = f"'last modified date' >= '{iso_date}'"

            # Fetch modules
            modules = self.fetch_modules_for_project(project_id, partial_warnings)
            module_name_by_id = {
                self.to_int(mod.get("id")): (mod.get("name") or "")
                for mod in modules
            }

            # Upsert modules
            modules_added = 0
            modules_updated = 0
            for mod in modules:
                result = self._db[collections.modules_tree].update_one(
                    {"qtestModuleId": mod.get("id"), "projectId": project_id},
                    {
                        "$set": {
                            "name": mod.get("name") or "",
                            "order": mod.get("order"),
                            "pid": mod.get("pid"),
                            "created_date": mod.get("created_date"),
                            "last_modified_date": mod.get("last_modified_date"),
                            "parent_id": mod.get("parent_id"),
                            "description": mod.get("description") or "",
                            "level": mod.get("_level"),
                            "projectName": project_name,
                            "updatedAt": timestamp.isoformat(),
                        },
                        "$setOnInsert": {
                            "id": str(__import__("uuid").uuid4()),
                            "qtestModuleId": mod.get("id"),
                            "projectId": project_id,
                            "sourceType": "qtest-module",
                            "app": "SmartNotes",
                            "createdAt": timestamp.isoformat(),
                        },
                    },
                    upsert=True,
                )
                if result.upserted_id is not None:
                    modules_added += 1
                elif result.modified_count > 0:
                    modules_updated += 1

            # Upsert test cases
            tc_added = 0
            tc_updated = 0
            page = 1
            used_search_fallback = False

            while True:
                payload = {
                    "object_type": "test-cases",
                    "fields": ["*"],
                    "query": query,
                    "page": page,
                    "page_size": 100,
                }
                try:
                    data = self._request(
                        "POST", "search", project_id=project_id, payload=payload
                    )
                    items = (data or {}).get("items") or []
                    if not items:
                        break

                    for record in items:
                        qtest_id = self.to_int(record.get("id"))
                        if qtest_id is None:
                            continue
                        module_id = self.to_int(record.get("parent_id"))
                        module_name = module_name_by_id.get(module_id, "")
                        normalized = self.normalize_testcase_doc(
                            project,
                            record,
                            module_id=module_id,
                            module_name=module_name,
                            timestamp=timestamp,
                        )

                        set_fields = {
                            k: v
                            for k, v in normalized.items()
                            if k
                            not in {
                                "id",
                                "projectId",
                                "qtestId",
                                "sourceType",
                                "app",
                                "createdAt",
                            }
                        }
                        result = self._db[collections.testcases_detail].update_one(
                            {"qtestId": qtest_id, "projectId": project_id},
                            {
                                "$set": set_fields,
                                "$setOnInsert": {
                                    "id": str(__import__("uuid").uuid4()),
                                    "qtestId": qtest_id,
                                    "projectId": project_id,
                                    "sourceType": "qtest-testcase",
                                    "app": "SmartNotes",
                                    "createdAt": timestamp.isoformat(),
                                },
                            },
                            upsert=True,
                        )

                        if result.upserted_id is not None:
                            tc_added += 1
                        elif result.modified_count > 0:
                            tc_updated += 1

                    if len(items) < 100:
                        break
                    page += 1
                except Exception as exc:
                    logger.warning(
                        f"incremental_sync search failed project={project_name} "
                        f"page={page} err={exc}"
                    )
                    status_code = getattr(getattr(exc, "response", None), "status_code", None)
                    if page == 1 and status_code == 400:
                        used_search_fallback = True
                        logger.warning(
                            "Falling back to module-based incremental sync for project=%s",
                            project_name,
                        )
                        fallback_counts = self._sync_testcases_incremental_by_modules(
                            project=project,
                            modules=modules,
                            module_name_by_id=module_name_by_id,
                            timestamp=timestamp,
                            project_id=project_id,
                            last_sync_date=last_sync_date,
                            partial_warnings=partial_warnings,
                        )
                        tc_added += fallback_counts["tc_added"]
                        tc_updated += fallback_counts["tc_updated"]
                    break

            # Update project metadata
            tc_count = self._db[collections.testcases_detail].count_documents(
                {"projectId": project_id}
            )
            mod_count = self._db[collections.modules_tree].count_documents(
                {"projectId": project_id}
            )

            self._db[collections.projects_meta].update_one(
                {"projectId": project_id},
                {
                    "$set": {
                        "testCaseCount": tc_count,
                        "moduleCount": mod_count,
                        "updatedAt": timestamp.isoformat(),
                        "name": project_name,
                        "description": project.get("description") or "",
                    },
                    "$setOnInsert": {
                        "id": str(__import__("uuid").uuid4()),
                        "projectId": project_id,
                        "sourceType": "qtest",
                        "app": "SmartNotes",
                        "createdAt": timestamp.isoformat(),
                    },
                },
                upsert=True,
            )

            duration = time.time() - start_time
            result = SyncResult(
                success=True,
                project_name=project_name,
                project_id=project_id,
                tc_added=tc_added,
                tc_updated=tc_updated,
                modules_added=modules_added,
                modules_updated=modules_updated,
                sync_type="incremental",
                duration_seconds=duration,
                partial=len(partial_warnings) > 0,
                warnings=partial_warnings,
            )
            if used_search_fallback:
                logger.info(
                    "Incremental sync used fallback: project=%s tc_added=%s tc_updated=%s",
                    project_name,
                    tc_added,
                    tc_updated,
                )
            logger.info(f"Incremental sync completed: {result}")
            return result

        except Exception as exc:
            duration = time.time() - start_time
            logger.exception(f"Incremental sync failed for project={project_name}")
            return SyncResult(
                success=False,
                project_name=project_name,
                project_id=project_id,
                sync_type="incremental",
                duration_seconds=duration,
                error=str(exc),
                partial=len(partial_warnings) > 0,
                warnings=partial_warnings,
            )

    @staticmethod
    def normalize_sync_date(value: Any) -> Optional[datetime]:
        """Normalize various date formats to datetime."""
        if value is None:
            return None
        if isinstance(value, datetime):
            return value
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                # qTest can return timezone offsets without colon (e.g. -0000)
                for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
                    try:
                        return datetime.strptime(value, fmt)
                    except ValueError:
                        continue
                return None
        return None

    def _sync_testcases_incremental_by_modules(
        self,
        *,
        project: Dict[str, Any],
        modules: List[Dict[str, Any]],
        module_name_by_id: Dict[Optional[int], str],
        timestamp: datetime,
        project_id: int,
        last_sync_date: datetime,
        partial_warnings: Optional[List[str]] = None,
    ) -> Dict[str, int]:
        """Fallback incremental strategy when qTest search query is rejected."""
        collections = self._config.collections
        tc_added = 0
        tc_updated = 0
        seen_qtest_ids: set = set()

        for mod in modules:
            mod_id = mod.get("id")
            list_items = self.fetch_testcases_for_module(
                project_id,
                mod_id,
                partial_warnings=partial_warnings,
            )
            if not list_items:
                continue

            unique_ids: List[int] = []
            for item in list_items:
                qtest_id = self.to_int(item.get("id"))
                if qtest_id is None or qtest_id in seen_qtest_ids:
                    continue
                seen_qtest_ids.add(qtest_id)
                unique_ids.append(qtest_id)

            if not unique_ids:
                continue

            details = self.fetch_testcase_details_batch(
                project_id,
                unique_ids,
                partial_warnings=partial_warnings,
            )
            for record in details:
                qtest_id = self.to_int(record.get("id"))
                if qtest_id is None:
                    continue

                incoming_dt = self.normalize_sync_date(record.get("last_modified_date"))
                existing = self._db[collections.testcases_detail].find_one(
                    {"qtestId": qtest_id, "projectId": project_id},
                    {"lastModifiedDate": 1},
                )
                if existing:
                    existing_dt = self.normalize_sync_date(existing.get("lastModifiedDate"))
                    if incoming_dt and existing_dt and incoming_dt <= existing_dt:
                        continue
                    if incoming_dt and incoming_dt <= last_sync_date:
                        continue

                module_id = self.to_int(record.get("parent_id"))
                module_name = module_name_by_id.get(module_id, "")
                normalized = self.normalize_testcase_doc(
                    project,
                    record,
                    module_id=module_id,
                    module_name=module_name,
                    timestamp=timestamp,
                )

                set_fields = {
                    k: v
                    for k, v in normalized.items()
                    if k
                    not in {
                        "id",
                        "projectId",
                        "qtestId",
                        "sourceType",
                        "app",
                        "createdAt",
                    }
                }
                result = self._db[collections.testcases_detail].update_one(
                    {"qtestId": qtest_id, "projectId": project_id},
                    {
                        "$set": set_fields,
                        "$setOnInsert": {
                            "id": str(__import__("uuid").uuid4()),
                            "qtestId": qtest_id,
                            "projectId": project_id,
                            "sourceType": "qtest-testcase",
                            "app": "SmartNotes",
                            "createdAt": timestamp.isoformat(),
                        },
                    },
                    upsert=True,
                )

                if result.upserted_id is not None:
                    tc_added += 1
                elif result.modified_count > 0:
                    tc_updated += 1

        return {"tc_added": tc_added, "tc_updated": tc_updated}

    def run(
        self,
        *,
        project_ids: Optional[Sequence[int]] = None,
        force_full: bool = False,
        full_import_concurrency: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Execute the complete sync pipeline.
        
        Args:
            project_ids: Optional list of project IDs to sync (all if None)
            force_full: Force full import for all projects (skip incremental)
            full_import_concurrency: Override concurrency setting
            
        Returns:
            Summary dictionary with results for each project and database counts
        """
        if full_import_concurrency is None:
            full_import_concurrency = self._config.full_import_concurrency
            
        logger.info(f"Starting sync pipeline: force_full={force_full}, concurrency={full_import_concurrency}")
        
        self.ensure_indexes()
        
        collections = self._config.collections
        projects = self.get_all_projects()
        
        if project_ids:
            allowed = set(project_ids)
            projects = [p for p in projects if self.to_int(p.get("id")) in allowed]
            logger.info(f"Filtered to {len(projects)} selected projects")

        incremental_results: List[SyncResult] = []
        full_import_projects: List[Dict[str, Any]] = []

        # Categorize projects
        for project in projects:
            project_id = project.get("id")
            existing = self._db[collections.projects_meta].find_one(
                {"projectId": project_id}
            )
            last_sync = self.normalize_sync_date(
                existing.get("updatedAt") if existing else None
            )

            if force_full or last_sync is None:
                full_import_projects.append(project)
            else:
                result = self.incremental_sync_project(project, last_sync)
                incremental_results.append(result)

        # Clean up before full import
        for project in full_import_projects:
            project_id = project.get("id")
            self._cleanup_project_for_full_import(project_id)

        # Execute full imports in parallel
        full_results: List[SyncResult] = []
        if full_import_projects:
            with ThreadPoolExecutor(
                max_workers=max(1, full_import_concurrency)
            ) as pool:
                futures = [
                    pool.submit(self.process_and_insert_project, p)
                    for p in full_import_projects
                ]
                for future in as_completed(futures):
                    full_results.append(future.result())

        # Gather final counts
        db_tc = self._db[collections.testcases_detail].count_documents({})
        db_mod = self._db[collections.modules_tree].count_documents({})
        db_proj = self._db[collections.projects_meta].count_documents({})

        summary = {
            "full_import_results": [r.to_dict() for r in full_results],
            "incremental_results": [r.to_dict() for r in incremental_results],
            "db_counts": {
                "testcases": db_tc,
                "modules": db_mod,
                "projects": db_proj,
            },
            "total_duration_seconds": sum(
                r.duration_seconds
                for r in (full_results + incremental_results)
            ),
        }
        
        logger.info(f"Sync pipeline completed: {len(full_results)} full, {len(incremental_results)} incremental")
        return summary

"""
Testcase-first search engine for qTest data.

This module provides robust backend search over the Mongo-backed qTest schema.
It supports project/module scoping, keyword search, exact ID lookup, path-based
module drill-down, and lexical similarity ranking.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, DefaultDict, Dict, List, Optional, Sequence, Set, Tuple

from pymongo import MongoClient

from app.config import Config

DB_NAME = "qtest_projects_v2"
PROJECTS_COLLECTION = "projects_meta"
MODULES_COLLECTION = "modules_tree"
TESTCASES_COLLECTION = "testcases_v2"
DEFAULT_LIMIT = 25
DEFAULT_OFFSET = 0
DEFAULT_CANDIDATE_CAP = 1500
DEFAULT_MODULE_TREE_CACHE_SIZE = 32
STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "has",
    "he",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "that",
    "the",
    "their",
    "to",
    "was",
    "were",
    "will",
    "with",
}


@dataclass(frozen=True)
class SearchFilters:
    project_id: Optional[int] = None
    module_id: Optional[int] = None
    module_path: Optional[str] = None
    qtest_id: Optional[int] = None
    status: Optional[List[str]] = None
    tc_type: Optional[List[str]] = None
    priority: Optional[List[str]] = None
    automation: Optional[List[str]] = None
    market: Optional[List[str]] = None
    shared: Optional[List[str]] = None
    name: Optional[str] = None
    has_steps: Optional[bool] = None
    has_description: Optional[bool] = None
    has_automation_content: Optional[bool] = None


@dataclass(frozen=True)
class SearchResult:
    project_id: int
    project_name: str
    module_id: Optional[int]
    module_name: str
    qtest_id: int
    name: str
    description: str
    precondition: str
    status: str
    tc_type: str
    priority: str
    automation: str
    automation_content: str
    automation_date: str
    functionality: str
    market: str
    shared: str
    test_steps: List[Dict[str, Any]]
    parent_id: Optional[int]
    score: float
    matched_fields: List[str]
    breadcrumb: str
    preview: str
    last_modified_date: str
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "projectId": self.project_id,
            "projectName": self.project_name,
            "moduleId": self.module_id,
            "moduleName": self.module_name,
            "qtestId": self.qtest_id,
            "name": self.name,
            "description": self.description,
            "precondition": self.precondition,
            "status": self.status,
            "tcType": self.tc_type,
            "priority": self.priority,
            "automation": self.automation,
            "automationContent": self.automation_content,
            "automationDate": self.automation_date,
            "functionality": self.functionality,
            "market": self.market,
            "shared": self.shared,
            "testSteps": self.test_steps,
            "parentId": self.parent_id,
            "score": self.score,
            "matchedFields": self.matched_fields,
            "breadcrumb": self.breadcrumb,
            "preview": self.preview,
            "lastModifiedDate": self.last_modified_date,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class SearchPage:
    query: str
    limit: int
    offset: int
    total: int
    results: List[SearchResult]
    filters: SearchFilters

    def to_dict(self) -> Dict[str, Any]:
        return {
            "query": self.query,
            "limit": self.limit,
            "offset": self.offset,
            "total": self.total,
            "results": [result.to_dict() for result in self.results],
            "filters": {
                "projectId": self.filters.project_id,
                "moduleId": self.filters.module_id,
                "modulePath": self.filters.module_path,
                "qtestId": self.filters.qtest_id,
                "status": self.filters.status,
                "tcType": self.filters.tc_type,
                "priority": self.filters.priority,
                "automation": self.filters.automation,
                "market": self.filters.market,
                "shared": self.filters.shared,
                "name": self.filters.name,
                "hasSteps": self.filters.has_steps,
                "hasDescription": self.filters.has_description,
                "hasAutomationContent": self.filters.has_automation_content,
            },
        }


class QTestSearchEngine:
    def __init__(self, mongo_conn_str: Optional[str] = None, db_name: str = DB_NAME) -> None:
        if not mongo_conn_str:
            config = Config()
            mongo_conn_str = config.AZURE_COSMOS_STRING
            if not mongo_conn_str:
                raise ValueError("Missing AZURE_COSMOS_STRING")
        _tls_kwargs: Dict[str, Any] = {}
        try:
            import certifi as _certifi
            _tls_kwargs["tlsCAFile"] = _certifi.where()
        except Exception:
            pass  # fall back to system trust store
        self._client = MongoClient(mongo_conn_str, serverSelectionTimeoutMS=30000, **_tls_kwargs)
        self._db = self._client[db_name]
        self._projects = self._db[PROJECTS_COLLECTION]
        self._modules = self._db[MODULES_COLLECTION]
        self._testcases = self._db[TESTCASES_COLLECTION]

    def close(self) -> None:
        self._client.close()

    @staticmethod
    def _norm_text(value: Any) -> str:
        text = str(value or "").strip().lower()
        return re.sub(r"\s+", " ", text)

    @classmethod
    def _tokens(cls, text: str) -> List[str]:
        raw = re.findall(r"[a-z0-9]+", cls._norm_text(text))
        return [token for token in raw if token not in STOP_WORDS and len(token) > 1]

    @staticmethod
    def _preview_text(doc: Dict[str, Any]) -> str:
        parts = [doc.get("description") or "", doc.get("precondition") or ""]
        for step in doc.get("testSteps") or []:
            if isinstance(step, dict):
                parts.append(step.get("description") or "")
                parts.append(step.get("expected") or "")
        joined = " ".join(part for part in parts if part).strip()
        return re.sub(r"\s+", " ", joined)[:240]

    @staticmethod
    def _breadcrumb(module_chain: Sequence[Dict[str, Any]]) -> str:
        names = [module.get("name") for module in module_chain if module.get("name")]
        return " / ".join(names)

    @lru_cache(maxsize=DEFAULT_MODULE_TREE_CACHE_SIZE)
    def _load_module_cache(self, project_id: int) -> Dict[str, Any]:
        docs = list(self._modules.find({"projectId": project_id}, {"_id": 0}))
        by_id = {int(doc.get("qtestModuleId")): doc for doc in docs if doc.get("qtestModuleId") is not None}
        children: DefaultDict[Optional[int], List[Dict[str, Any]]] = defaultdict(list)
        for doc in docs:
            children[doc.get("parentId")].append(doc)
        return {"docs": docs, "by_id": by_id, "children": children}

    def _subtree_module_ids(self, project_id: int, root_id: int) -> Set[int]:
        """BFS from root_id, returning root and all descendant qtestModuleIds."""
        cache = self._load_module_cache(project_id)
        children = cache["children"]  # parentId -> [child docs]
        result: Set[int] = set()
        queue = [root_id]
        while queue:
            cur = queue.pop()
            result.add(cur)
            for child_doc in children.get(cur, []):
                child_id = child_doc.get("qtestModuleId")
                if child_id is not None:
                    queue.append(int(child_id))
        return result

    def _module_chain(self, project_id: int, module_id: Optional[int]) -> List[Dict[str, Any]]:
        if module_id is None:
            return []
        cache = self._load_module_cache(project_id)
        by_id = cache["by_id"]
        chain: List[Dict[str, Any]] = []
        current = by_id.get(int(module_id))
        seen: set[int] = set()
        while current:
            current_id = current.get("qtestModuleId")
            if current_id in seen:
                break
            seen.add(current_id)
            chain.append(current)
            parent_id = current.get("parentId")
            current = by_id.get(int(parent_id)) if parent_id is not None else None
        chain.reverse()
        return chain

    def _module_ids_for_path(self, project_id: int, module_path: str) -> List[int]:
        path_tokens = [segment.strip().lower() for segment in module_path.split("/") if segment.strip()]
        if not path_tokens:
            return []

        cache = self._load_module_cache(project_id)
        docs = cache["docs"]
        matches: List[int] = []

        for doc in docs:
            name = self._norm_text(doc.get("name"))
            if path_tokens[-1] not in name:
                continue
            chain = self._module_chain(project_id, doc.get("qtestModuleId"))
            breadcrumb = self._norm_text(self._breadcrumb(chain))
            if all(token in breadcrumb for token in path_tokens):
                qtest_module_id = doc.get("qtestModuleId")
                if qtest_module_id is not None:
                    matches.append(int(qtest_module_id))
        if matches:
            return sorted(set(matches))

        for doc in docs:
            if path_tokens[-1] in self._norm_text(doc.get("name")):
                qtest_module_id = doc.get("qtestModuleId")
                if qtest_module_id is not None:
                    matches.append(int(qtest_module_id))
        return sorted(set(matches))

    def _parse_filters(self, raw: Dict[str, Any]) -> SearchFilters:
        def parse_int(value: Any) -> Optional[int]:
            try:
                return int(value)
            except Exception:
                return None

        def parse_list(value: Any) -> Optional[List[str]]:
            if value is None:
                return None
            if isinstance(value, list):
                cleaned = [str(item).strip() for item in value if str(item).strip()]
                return cleaned or None
            if isinstance(value, str):
                cleaned = [token.strip() for token in value.split(",") if token.strip()]
                return cleaned or None
            return [str(value)]

        return SearchFilters(
            project_id=parse_int((raw.get("project_ids") or [None])[0] if isinstance(raw.get("project_ids"), list) else raw.get("project_ids")),
            module_id=parse_int(raw.get("module_id")),  # noqa: E501
            module_path=(raw.get("module_path") or None),
            qtest_id=parse_int(raw.get("qtest_id")),
            status=parse_list(raw.get("status")),
            tc_type=parse_list(raw.get("tc_type") or raw.get("tcType")),
            priority=parse_list(raw.get("priority")),
            automation=parse_list(raw.get("automation")),
            market=parse_list(raw.get("market")),
            shared=parse_list(raw.get("shared")),
            name=(raw.get("name") or None),
            has_steps=raw.get("has_steps"),
            has_description=raw.get("has_description"),
            has_automation_content=raw.get("has_automation_content"),
        )

    def _query_token_facets(self, query: str) -> Tuple[SearchFilters, str]:
        raw_tokens = query.strip().split()
        consumed = [False] * len(raw_tokens)
        parsed: Dict[str, Any] = {}
        remaining: List[str] = []

        def absorb(prefixes: Sequence[str], key: str) -> None:
            for idx, token in enumerate(raw_tokens):
                if consumed[idx]:
                    continue
                for prefix in prefixes:
                    if token.lower().startswith(prefix):
                        value = token[len(prefix) :]
                        if value:
                            parsed.setdefault(key, []).append(value)
                            consumed[idx] = True
                            break

        absorb(("project:",), "project_ids")  # collected as list, coerced to single below
        absorb(("projectid:",), "project_ids")
        absorb(("module:",), "module_path")
        absorb(("path:",), "module_path")
        absorb(("id:", "qtestid:"), "qtest_id")
        absorb(("status:",), "status")
        absorb(("type:", "tctype:"), "tc_type")
        absorb(("priority:",), "priority")
        absorb(("automation:",), "automation")
        absorb(("market:",), "market")
        absorb(("shared:",), "shared")

        for idx, token in enumerate(raw_tokens):
            if not consumed[idx]:
                remaining.append(token)

        raw = {
            "project_ids": (parsed.get("project_ids") or [None])[:1],  # keep first only
            "module_path": " ".join(parsed.get("module_path") or []) or None,
            "qtest_id": (parsed.get("qtest_id") or [None])[0],
            "status": parsed.get("status"),
            "tc_type": parsed.get("tc_type"),
            "priority": parsed.get("priority"),
            "automation": parsed.get("automation"),
            "market": parsed.get("market"),
            "shared": parsed.get("shared"),
        }
        return self._parse_filters(raw), " ".join(remaining).strip()

    def _project_scope_match(self, doc: Dict[str, Any], filters: SearchFilters) -> bool:
        if filters.project_id is not None and int(doc.get("projectId") or 0) != filters.project_id:
            return False
        return True

    @staticmethod
    def _field_contains(doc_value: Any, target_values: Optional[List[str]]) -> bool:
        if not target_values:
            return True
        value = str(doc_value or "").strip().lower()
        return any(target.lower() in value for target in target_values)

    def _testcase_matches_filters(self, doc: Dict[str, Any], filters: SearchFilters) -> bool:
        if not self._project_scope_match(doc, filters):
            return False
        if filters.qtest_id is not None and int(doc.get("qtestId") or 0) != filters.qtest_id:
            return False
        if filters.module_id is not None:
            project_id = int(doc.get("projectId") or 0)
            subtree = self._subtree_module_ids(project_id, filters.module_id)
            if int(doc.get("moduleId") or 0) not in subtree:
                return False
        if filters.name and filters.name.lower() not in self._norm_text(doc.get("name")):
            return False
        if not self._field_contains(doc.get("status"), filters.status):
            return False
        if not self._field_contains(doc.get("tcType") or doc.get("tc_type"), filters.tc_type):
            return False
        if not self._field_contains(doc.get("priority"), filters.priority):
            return False
        if not self._field_contains(doc.get("automation"), filters.automation):
            return False
        if not self._field_contains(doc.get("market"), filters.market):
            return False
        if not self._field_contains(doc.get("shared"), filters.shared):
            return False
        if filters.has_steps is True and not (doc.get("testSteps") or []):
            return False
        if filters.has_steps is False and (doc.get("testSteps") or []):
            return False
        if filters.has_description is True and not self._norm_text(doc.get("description")):
            return False
        if filters.has_description is False and self._norm_text(doc.get("description")):
            return False
        if filters.has_automation_content is True and not self._norm_text(doc.get("automationContent")):
            return False
        if filters.has_automation_content is False and self._norm_text(doc.get("automationContent")):
            return False
        return True

    def _candidate_docs(self, filters: SearchFilters, query_text: str) -> List[Dict[str, Any]]:
        if filters.project_id is not None:
            base_query: Dict[str, Any] = {"projectId": filters.project_id}
        else:
            base_query = {}

        if filters.module_id is not None:
            if filters.project_id is not None:
                subtree_ids = self._subtree_module_ids(filters.project_id, filters.module_id)
                base_query["moduleId"] = {"$in": list(subtree_ids)}
            else:
                base_query["moduleId"] = filters.module_id
        if filters.qtest_id is not None:
            base_query["qtestId"] = filters.qtest_id
        if filters.name:
            base_query["name"] = {"$regex": re.escape(filters.name), "$options": "i"}
        # Push categorical filters into the Mongo query so the 1500-doc candidate
        # cap never hides results that would pass the post-filter.
        if filters.status:
            base_query["status"] = {"$in": filters.status}
        if filters.priority:
            # Use regex per value to handle both "Medium" and "3-Medium" styles.
            if len(filters.priority) == 1:
                base_query["priority"] = {"$regex": re.escape(filters.priority[0]), "$options": "i"}
            else:
                base_query["$and"] = base_query.get("$and", []) + [
                    {"$or": [{"priority": {"$regex": re.escape(v), "$options": "i"}} for v in filters.priority]}
                ]
        if filters.tc_type:
            base_query["tcType"] = {"$in": filters.tc_type}

        scoped_query = dict(base_query)

        if query_text:
            fields = [
                "name",
                "description",
                "precondition",
                "moduleName",
                "projectName",
                "automationContent",
                "functionality",
                "status",
                "tcType",
                "priority",
                "market",
                "shared",
                "testSteps.description",
                "testSteps.expected",
            ]

            clauses: List[Dict[str, Any]] = []
            phrase = self._norm_text(query_text)
            if phrase:
                # Phrase clause keeps high precision when contiguous text exists.
                phrase_regex = {"$regex": re.escape(phrase), "$options": "i"}
                clauses.extend({field: phrase_regex} for field in fields)

            # Token clauses broaden recall for natural-language queries.
            for token in self._tokens(query_text):
                token_regex = {"$regex": re.escape(token), "$options": "i"}
                clauses.extend({field: token_regex} for field in fields)

            if clauses:
                base_query["$or"] = clauses

        projection = {
            "_id": 0,
            "projectId": 1,
            "projectName": 1,
            "moduleId": 1,
            "moduleName": 1,
            "qtestId": 1,
            "name": 1,
            "description": 1,
            "precondition": 1,
            "status": 1,
            "tcType": 1,
            "priority": 1,
            "automation": 1,
            "automationContent": 1,
            "automationDate": 1,
            "functionality": 1,
            "market": 1,
            "shared": 1,
            "testSteps": 1,
            "parentId": 1,
            "last_modified_date": 1,
        }
        docs = list(self._testcases.find(base_query, projection).limit(DEFAULT_CANDIDATE_CAP))

        # Fallback for sparse phrase/token hits: keep scope and let ranker decide.
        if query_text and not docs:
            docs = list(self._testcases.find(scoped_query, projection).limit(DEFAULT_CANDIDATE_CAP))

        return docs

    def _module_name_by_id(self, project_id: int, module_id: Optional[int]) -> str:
        if module_id is None:
            return ""
        cache = self._load_module_cache(project_id)
        doc = cache["by_id"].get(int(module_id))
        return str(doc.get("name") or "") if doc else ""

    def _score_doc(
        self,
        doc: Dict[str, Any],
        query_text: str,
        filters: SearchFilters,
        module_chain: Sequence[Dict[str, Any]],
    ) -> Tuple[float, List[str], str]:
        tokens = self._tokens(query_text)
        text_blob = " ".join(
            [
                doc.get("name") or "",
                doc.get("description") or "",
                doc.get("precondition") or "",
                doc.get("moduleName") or "",
                doc.get("projectName") or "",
                doc.get("automationContent") or "",
                doc.get("functionality") or "",
                doc.get("market") or "",
                doc.get("shared") or "",
                " ".join(
                    (step.get("description") or "") + " " + (step.get("expected") or "")
                    for step in (doc.get("testSteps") or [])
                    if isinstance(step, dict)
                ),
                self._breadcrumb(module_chain),
            ]
        ).lower()

        matched_fields: List[str] = []
        score = 0.0
        reason_parts: List[str] = []

        if filters.qtest_id is not None and int(doc.get("qtestId") or 0) == filters.qtest_id:
            score += 100.0
            matched_fields.append("qtestId")
            reason_parts.append("exact_id")

        if query_text:
            query_norm = self._norm_text(query_text)
            if query_norm and query_norm in self._norm_text(doc.get("name")):
                score += 30.0
                matched_fields.append("name")
                reason_parts.append("name_contains")
            if query_norm and query_norm in self._norm_text(doc.get("description")):
                score += 16.0
                matched_fields.append("description")
            if query_norm and query_norm in self._norm_text(doc.get("precondition")):
                score += 12.0
                matched_fields.append("precondition")
            if query_norm and query_norm in self._norm_text(doc.get("moduleName")):
                score += 18.0
                matched_fields.append("moduleName")
            if query_norm and query_norm in self._norm_text(doc.get("projectName")):
                score += 10.0
                matched_fields.append("projectName")

            for token in tokens:
                if token in text_blob:
                    matched_fields.append(token)
                    score += 1.0 + min(4.0, math.log(1 + len(token)))

            if tokens:
                token_counter = Counter(tokens)
                for token, count in token_counter.items():
                    if token in self._norm_text(doc.get("name")):
                        score += 6.0 * count
                        matched_fields.append("name")
                    if token in self._norm_text(doc.get("moduleName")):
                        score += 4.0 * count
                        matched_fields.append("moduleName")
                    if token in self._norm_text(doc.get("description")):
                        score += 2.5 * count
                        matched_fields.append("description")
                    if token in self._norm_text(doc.get("precondition")):
                        score += 2.0 * count
                        matched_fields.append("precondition")
                    if token in self._norm_text(doc.get("functionality")):
                        score += 1.5 * count
                        matched_fields.append("functionality")
                    if token in self._norm_text(doc.get("market")):
                        score += 1.0 * count
                        matched_fields.append("market")
                    if token in self._norm_text(doc.get("status")):
                        score += 1.0 * count
                        matched_fields.append("status")
                    if token in self._norm_text(doc.get("tcType")):
                        score += 1.0 * count
                        matched_fields.append("tcType")
                    if token in self._norm_text(doc.get("priority")):
                        score += 1.0 * count
                        matched_fields.append("priority")
                    if token in self._norm_text(doc.get("automation")):
                        score += 1.0 * count
                        matched_fields.append("automation")

                step_text = self._norm_text(
                    " ".join(
                        f"{step.get('description') or ''} {step.get('expected') or ''}"
                        for step in (doc.get("testSteps") or [])
                        if isinstance(step, dict)
                    )
                )
                if any(token in step_text for token in tokens):
                    score += 3.0
                    matched_fields.append("testSteps")

        if filters.project_id is not None:
            score += 1.5
            reason_parts.append("project_scope")
        if filters.module_id is not None:
            score += 1.5
            reason_parts.append("module_scope")
        if module_chain:
            score += min(6.0, len(module_chain) * 0.75)
            matched_fields.append("breadcrumb")

        if self._norm_text(doc.get("last_modified_date")):
            score += 0.01

        reason = ",".join(dict.fromkeys(reason_parts)) or "keyword_match"
        return score, sorted(set(matched_fields)), reason

    def _shape_result(self, doc: Dict[str, Any], score: float, matched_fields: List[str], reason: str) -> SearchResult:
        project_id = int(doc.get("projectId") or 0)
        module_id = doc.get("moduleId")
        module_chain = self._module_chain(project_id, module_id)
        breadcrumb = self._breadcrumb(module_chain)
        preview = self._preview_text(doc)
        return SearchResult(
            project_id=project_id,
            project_name=str(doc.get("projectName") or ""),
            module_id=int(module_id) if module_id is not None else None,
            module_name=str(doc.get("moduleName") or self._module_name_by_id(project_id, module_id) or ""),
            qtest_id=int(doc.get("qtestId") or 0),
            name=str(doc.get("name") or ""),
            description=str(doc.get("description") or ""),
            precondition=str(doc.get("precondition") or ""),
            status=str(doc.get("status") or ""),
            tc_type=str(doc.get("tcType") or doc.get("tc_type") or ""),
            priority=str(doc.get("priority") or ""),
            automation=str(doc.get("automation") or ""),
            automation_content=str(doc.get("automationContent") or ""),
            automation_date=str(doc.get("automationDate") or ""),
            functionality=str(doc.get("functionality") or ""),
            market=str(doc.get("market") or ""),
            shared=str(doc.get("shared") or ""),
            test_steps=list(doc.get("testSteps") or []),
            parent_id=int(doc.get("parentId") or 0) if doc.get("parentId") is not None else None,
            score=round(float(score), 6),
            matched_fields=matched_fields,
            breadcrumb=breadcrumb,
            preview=preview,
            last_modified_date=str(doc.get("last_modified_date") or doc.get("lastModifiedDate") or ""),
            reason=reason,
        )

    def _search_project(self, query: str, filters: SearchFilters, *, limit: int, offset: int) -> SearchPage:
        docs = self._candidate_docs(filters, query)
        if filters.module_path and not filters.module_id:
            pid = filters.project_id if filters.project_id is not None else (
                int(docs[0].get("projectId") or 0) if docs else 0
            )
            module_ids = self._module_ids_for_path(pid, filters.module_path)
            if module_ids:
                docs = [
                    doc for doc in docs
                    if int(doc.get("projectId") or 0) == pid and int(doc.get("moduleId") or 0) in module_ids
                ]

        docs = [doc for doc in docs if self._testcase_matches_filters(doc, filters)]

        scored: List[SearchResult] = []
        for doc in docs:
            project_id = int(doc.get("projectId") or 0)
            module_chain = self._module_chain(project_id, doc.get("moduleId"))
            score, matched_fields, reason = self._score_doc(doc, query, filters, module_chain)
            scored.append(self._shape_result(doc, score, matched_fields, reason))

        scored.sort(key=lambda item: (-item.score, item.project_id, item.module_id or 0, item.qtest_id))
        total = len(scored)
        page_results = scored[offset : offset + limit]
        return SearchPage(query=query, limit=limit, offset=offset, total=total, results=page_results, filters=filters)

    def search(
        self,
        query: str,
        *,
        project_id: Optional[int] = None,
        module_id: Optional[int] = None,
        module_path: Optional[str] = None,
        qtest_id: Optional[int] = None,
        filters: Optional[Dict[str, Any]] = None,
        mode: str = "similar",
        limit: int = DEFAULT_LIMIT,
        offset: int = DEFAULT_OFFSET,
    ) -> SearchPage:
        filters = filters or {}
        base_filters = self._parse_filters(
            {
                **filters,
                "project_ids": [project_id] if project_id is not None else None,
                "module_id": module_id,
                "module_path": module_path,
                "qtest_id": qtest_id,
            }
        )
        parsed_filters, remainder = self._query_token_facets(query)

        merged = SearchFilters(
            project_id=base_filters.project_id if base_filters.project_id is not None else parsed_filters.project_id,
            module_id=base_filters.module_id or parsed_filters.module_id,
            module_path=base_filters.module_path or parsed_filters.module_path,
            qtest_id=base_filters.qtest_id or parsed_filters.qtest_id,
            status=base_filters.status or parsed_filters.status,
            tc_type=base_filters.tc_type or parsed_filters.tc_type,
            priority=base_filters.priority or parsed_filters.priority,
            automation=base_filters.automation or parsed_filters.automation,
            market=base_filters.market or parsed_filters.market,
            shared=base_filters.shared or parsed_filters.shared,
            name=base_filters.name or parsed_filters.name,
            has_steps=base_filters.has_steps,
            has_description=base_filters.has_description,
            has_automation_content=base_filters.has_automation_content,
        )

        _ = mode
        return self._search_project(remainder or query, merged, limit=limit, offset=offset)

    def list_projects(self, limit: int = 200, query: Optional[str] = None) -> List[Dict[str, Any]]:
        mongo_query: Dict[str, Any] = {}
        if query:
            mongo_query["name"] = {"$regex": re.escape(query), "$options": "i"}
        projection = {"_id": 0, "projectId": 1, "name": 1, "testCaseCount": 1, "moduleCount": 1, "updatedAt": 1}
        return list(self._projects.find(mongo_query, projection).sort("projectId", 1).limit(limit))

    def list_modules(self, project_id: int, parent_id: Optional[int] = None) -> List[Dict[str, Any]]:
        # Root-level modules are stored with level=1.  Their parentId points to the
        # qTest project-root container which is not ingested as a document, so
        # querying parentId=null always returns 0 results.
        if parent_id is None:
            query: Dict[str, Any] = {"projectId": project_id, "level": 1}
        else:
            query = {"projectId": project_id, "parentId": parent_id}
        projection = {"_id": 0, "qtestModuleId": 1, "name": 1, "parentId": 1, "level": 1}
        return list(self._modules.find(query, projection))

    def list_facets(self, project_id: int) -> Dict[str, Any]:
        """Return sorted distinct values for status, priority, and tcType for the given project."""
        scope = {"projectId": project_id}
        def _distinct(field: str) -> List[str]:
            return sorted(v for v in self._testcases.distinct(field, scope) if v)
        return {
            "status": _distinct("status"),
            "priority": _distinct("priority"),
            "tc_type": _distinct("tcType"),
        }

    def get_testcase(self, project_id: int, qtest_id: int) -> Optional[Dict[str, Any]]:
        return self._testcases.find_one({"projectId": project_id, "qtestId": qtest_id}, {"_id": 0})

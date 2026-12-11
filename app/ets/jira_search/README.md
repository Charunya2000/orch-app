# JIRA Search Module

Prompt-based and filter-based Jira issue search with multi-signal reranking, LLM-assisted RCA, and generalized project-aware search.

| | |
|---|---|
| **Base path** | `/api/jira-search` |
| **Base host** | Environment-dependent. Use `{{base_url}}` in Postman or configure via service settings. |
| **`project_id` default** | `KPMC` applies to `/search` and `/query/interpret` only. `/rca`, `/rca-summary`, and `/rca-analytics` require `project_id` explicitly in the request body. |

---

## Quick Start

### Minimal generalized search
```bash
curl -X POST {base_url}/api/jira-search/search \
  -H "Content-Type: application/json" \
  -d '{
    "project_id": "KPMC",
    "prompt": "billing invoice member account",
    "filters": { "updated_range_days": 365 },
    "pagination": { "limit": 25, "offset": 0 }
  }'
```

### Minimal RCA search
```bash
curl -X POST {base_url}/api/jira-search/rca \
  -H "Content-Type: application/json" \
  -d '{
    "project_id": "KPMC",
    "prompt": "deployment request failed after config update in VS-8",
    "include_explanation": true
  }'
```

### Health check
```bash
curl {base_url}/api/jira-search/health
```

---

## Endpoint Reference

### Generalized Search

> `project_id` defaults to `KPMC` when omitted on `/search` and `/query/interpret`.

| Method | Path | Description |
|--------|------|-------------|
| POST | `/search` | Prompt and/or filter-based issue search with optional reranking |
| POST | `/query/interpret` | Convert prompt into intent and suggested filters (preview before search) |
| GET | `/catalog/projects` | Supported projects and capability notes |
| GET | `/catalog/filters?project_id=KPMC` | Available filter values for a project |

### RCA (Defect Analysis)

> `project_id` is required in the request body for all RCA endpoints — there is no default.

| Method | Path | Description |
|--------|------|-------------|
| POST | `/rca` | Find similar resolved defects using multi-signal scoring |
| POST | `/rca-summary` | LLM-generated structured RCA narrative from search results |
| POST | `/rca-analytics` | Aggregate defect analytics with LLM-synthesized markdown answer |
| POST | `/feedback` | Submit helpfulness feedback on an RCA result |
| GET | `/team-insights/{team_id}` | Team historical defect patterns |
| GET | `/health` | Jira, MongoDB, and OpenAI connectivity status |
| GET | `/config-summary` | Non-sensitive active configuration |

---

## Request and Response Schemas

### POST /search

**Request**
```json
{
  "project_id": "KPMC",
  "prompt": "open defects in member billing with invoice discrepancies",
  "retrieval": {
    "top_k": 50,
    "candidate_pool": 100
  },
  "ranking": {
    "strategy": "hybrid",
    "rerank": true,
    "rerank_top_n": 30,
    "weights": { "semantic": 0.60, "field_match": 0.30, "metadata": 0.10 }
  },
  "filters": {
    "statuses": ["Open", "Evaluation"],
    "priorities": ["High"],
    "issue_types": ["Defect"],
    "updated_range_days": 180,
    "project_specific": {
      "value_stream": ["VS-3 Member Billing and Finance"],
      "roadmap_category": [],
      "line_of_business": [],
      "sprint": []
    }
  },
  "sort": { "by": "relevance", "direction": "desc" },
  "pagination": { "limit": 25, "offset": 0 },
  "fields": {
    "include_core": true,
    "include_description": true,
    "include_acceptance_criteria": true,
    "include_project_attributes": true
  },
  "options": {
    "include_explanations": true,
    "include_score_breakdown": true,
    "mode": "targeted_search"
  }
}
```

**Response**
```json
{
  "status": "success",
  "query_id": "1a2b3c4d-...",
  "project_id": "KPMC",
  "resolved_mode": "targeted_search",
  "interpreted_intent": "defect_rca",
  "retrieval_info": {
    "top_k_requested": 50,
    "candidate_pool_scanned": 87,
    "rerank_applied": true,
    "reranked_count": 30
  },
  "applied_filters": { "statuses": ["Open","Evaluation"], "priorities": ["High","2 - High"], "..." : "..." },
  "total_matches": 87,
  "returned": 25,
  "latency_ms": 2100,
  "results": [
    {
      "key": "KPMC-310000",
      "title": "Multiple invoices for same month generated with one incorrect",
      "summary": "Multiple invoices for same month generated with one incorrect",
      "description": "During monthly billing cycle...",
      "acceptance_criteria": "Invoice generation should produce one invoice per billing month.",
      "status": "Evaluation",
      "priority": "2 - High",
      "issue_type": "Defect",
      "created": "2026-07-15T09:00:00Z",
      "updated": "2026-07-20T14:05:00Z",
      "labels": [],
      "components": ["ORMB"],
      "project_fields": {
        "value_stream": "VS-3 Member Billing and Finance",
        "roadmap_category": "2026 Aug Release",
        "line_of_business": null,
        "sprint": "KPMC VS2 Iteration 14.1"
      },
      "project_attributes": {
        "program_increment": null,
        "epic_name": "AppBuild August Go-Live Epic",
        "regions": "CO",
        "requirement_status": "Uncovered",
        "target_area": null
      },
      "score": {
        "total": 0.83,
        "signals": { "semantic": 0.62, "field_match": 0.21, "metadata": 0.0 },
        "rank_stage": "reranked",
        "candidate_rank": 3,
        "final_rank": 1
      },
      "explanation": "Strong keyword and semantic alignment with prompt"
    }
  ],
  "warnings": ["line_of_business has sparse population for project KPMC"]
}
```

---

### POST /query/interpret

**Request**
```json
{
  "project_id": "KPMC",
  "prompt": "show open deployment requests in VS-8 for last 30 days"
}
```

**Response**
```json
{
  "status": "success",
  "project_id": "KPMC",
  "intent": "general_search",
  "analysis_depth": "focused",
  "suggested_filters": {
    "statuses": ["Open"],
    "issue_types": ["Deployment Request"],
    "updated_range_days": 30,
    "project_specific": { "value_stream": ["VS-8 Publish Service"] }
  },
  "keywords": ["deployment", "request", "VS-8", "open"],
  "confidence": "high"
}
```

---

### POST /rca

**Request**
```json
{
  "project_id": "KPMC",
  "prompt": "deployment request failed after config update in VS-8 publish service",
  "defect_issue_id": null,
  "include_explanation": true
}
```

**Response**
```json
{
  "query_id": "abc-123",
  "status": "success",
  "project_id": "KPMC",
  "defect_type": "config",
  "keywords": ["deployment", "config", "publish", "VS-8"],
  "total_results": 42,
  "returned_results": 10,
  "latency_ms": 2800,
  "results": [
    {
      "rank": 1,
      "key": "KPMC-302401",
      "summary": "Deployment Request for Defect KPMC-302400 - VS-8",
      "status": "DevOps Review",
      "priority": "2 - High",
      "total_score": 0.89,
      "signals": {
        "semantic": { "score": 0.85, "contribution": 0.51, "reason": "text similarity: 0.85" },
        "field_match": { "score": 0.90, "contribution": 0.36, "reason": "keywords: deployment(summary), config(desc)" }
      },
      "explanation": "Strong semantic and field match on deployment + config failure pattern"
    }
  ]
}
```

---

### POST /rca-summary

**Request**
```json
{
  "project_id": "KPMC",
  "original_prompt": "deployment request failed after config update in VS-8",
  "query_id": null,
  "defect_issue_id": null,
  "include_explanation": false
}
```

**Response**
```json
{
  "status": "success",
  "query_id": "abc-123",
  "defect_restatement": "Deployment request failed following a configuration update...",
  "rca": "Evidence from similar defects indicates the most likely cause is...",
  "likely_root_causes": ["Config drift during release", "Missing validation gate"],
  "similar_defects": [
    { "key": "KPMC-302401", "summary": "...", "correlation": "Shared config failure pattern" }
  ],
  "recommended_actions": ["Check release diff", "Validate config before deployment"],
  "suggested_issue": "KPMC-302401 is the strongest match because...",
  "confidence_level": "Medium"
}
```

---

### POST /rca-analytics

**Request**
```json
{
  "project_id": "KPMC",
  "query": "top root causes for high priority defects in last 90 days",
  "sort_by": "count",
  "limit": 50,
  "date_range_days": 90
}
```

**Response**
```json
{
  "status": "success",
  "query_id": "xyz-456",
  "answer": "## Top Root Causes (KPMC, last 90 days)\n\n- **Environment/Configuration**: 12 defects (40%)..."
}
```

---

## Filter Reference

### General filters (all projects)

| Field | Type | Notes |
|-------|------|-------|
| `statuses` | `string[]` | Open, Evaluation, Fix In-progress, To Do, Done, Closed, Resolved |
| `priorities` | `string[]` | High, Critical, Medium, Low — auto-expanded to numbered variants |
| `issue_types` | `string[]` | Defect, Deployment Request, Epic, Task, Story, Sub-task |
| `updated_range_days` | `int` | 1–730 |
| `created_range_days` | `int` | 1–730 |
| `labels_any` | `string[]` | OR match on label values |

### KPMC project-specific filters

| Field | Type | Custom Field |
|-------|------|-------------|
| `value_stream` | `string[]` | `customfield_13900` |
| `roadmap_category` | `string[]` | `customfield_28700` |
| `line_of_business` | `string[]` | `customfield_26807` (sparse) |
| `sprint` | `string[]` | `customfield_10105` |

**Note:** Project-specific fields are applied as post-retrieval filters since they are not indexed for JQL in this Jira instance.

### KPMC value_stream allowed values
- `VS-1 Customer Install and Maintenance`
- `VS-2 Enroll & Maintain Members`
- `VS-3 Member Billing and Finance`
- `VS-6 Provide Membership Data to Downstream Customers (includes Data Warehouses)`
- `VS-8 Publish Service`
- `PR-9 Correspondence & Notifications`
- `PR-10 Medicare Member Management`

---

## Retrieval and Ranking

### How prompt-to-query works

1. **LLM interpretation** — Prompt sent to Azure OpenAI to extract `defect_type`, `keywords`, `query_intent`, `analysis_depth`.
2. **Deterministic enrichment** — Text rules infer status, priority, issue_type, date window, and VS shortcuts (VS-3, PR-9, etc.) from prompt text.
3. **Filter merge** — Explicit request filters always take priority; inferred values fill gaps.
4. **Tiered JQL** — Four tiers built from strict to broad. Jira HTTP 400 triggers automatic fallback.

| Tier | JQL content |
|------|-------------|
| 1 | All filters + prompt keywords |
| 2 | All filters, no keywords |
| 3 | Core safe filters only (no labels, no project-specific) |
| 4 | Project-only broadest fallback |

### Scoring signals (rerank mode)

| Signal | Weight | Description |
|--------|--------|-------------|
| `semantic` | 0.60 | Embedding cosine similarity |
| `field_match` | 0.30 | Keyword presence in summary and description |
| `metadata` | 0.10 | Component and priority alignment |
| `recency` | 0.00 | Disabled (re-enable in config) |
| `team_signal` | 0.00 | Disabled (re-enable in config) |

---

## Module Structure

```
app/ets/jira_search/
├── config.py          # Configuration (Jira, Cosmos, OpenAI, scoring weights)
├── models.py          # Pydantic schemas — RCA and generalized search contracts
├── analyzer.py        # LLM prompt analysis + deterministic JQL building
├── jira_client.py     # Jira REST API wrapper with retry
├── scorer.py          # 5-signal scoring and deduplication engine
├── embeddings.py      # Azure OpenAI Ada-002 embeddings with caching
├── search.py          # RCA engine + generalized search engine
├── database.py        # Cosmos/MongoDB collections (history, cache, patterns)
├── routes.py          # FastAPI router — all endpoints
└── utils.py           # Helpers (keyword extraction, defect classification)
```

---

## Architecture

### Module Structure

```
app/ets/jira_search/
├── __init__.py              # Package exports
├── config.py                # Configuration management
├── models.py                # Pydantic request/response schemas
├── utils.py                 # Utility functions (keyword extraction, classification)
├── database.py              # MongoDB management (query_history, team_patterns)
├── embeddings.py            # Ada-002 embedding generation + caching
├── jira_client.py           # JIRA REST API wrapper
├── analyzer.py              # Prompt analysis + JQL building
├── scorer.py                # 5-signal scoring engine
├── search.py                # Main RCA search orchestrator
├── routes.py                # FastAPI endpoints
└── README.md                # This file
```

### Data Flow

```
User Input (project_id, defect_summary, description)
    ↓
[analyzer] → Extract keywords, defect_type, components, priority
    ↓
[jql_builder] → Build intelligent JQL query
    ↓
[jira_client] → Query JIRA live (up to 100 results)
    ↓
[scorer] → Apply 5 signals:
    - Semantic (embedding similarity)
    - Field match (keyword presence)
    - Metadata (component/priority alignment + team patterns)
    - Recency (exponential decay by age)
    - Team signal (team historical patterns)
    ↓
[formatter] → Format results with explanations
    ↓
RCAResponse (ranked results with score breakdown)
```

---

## Components

### 1. Config (`config.py`)

Centralized configuration management.

**Key Settings:**
- JIRA_BASE_URL, JIRA_TOKEN, JIRA_PROJECT
- MONGODB_URI, MONGODB_DB_JIRA
- OPENAI_EMBEDDING_MODEL (ada-002)
- SCORING_WEIGHTS (semantic 0.30, field_match 0.20, metadata 0.15, recency 0.20, team_signal 0.15)
- Cache TTLs (results 30min, team_patterns 1hr, embeddings 24hr)

**Usage:**
```python
from app.ets.jira_search.config import get_config
config = get_config()
print(config.JIRA_PROJECT)  # "VVE"
```

### 2. Models (`models.py`)

Pydantic models for API contracts.

**Request Models:**
- `RCARequest` - Main search (project_id, defect_summary, description, team_id, limit)
- `FeedbackRequest` - User feedback (was_helpful, found_solution, notes)

**Response Models:**
- `RCAResponse` - Search results with query metadata
- `RCAResult` - Individual ranked result with signals
- `SignalScore` - Per-signal score breakdown
- `TeamInsightsResponse` - Team patterns (defect types, components, success rate)
- `HealthResponse` - System health (JIRA, MongoDB, OpenAI)

### 3. Utils (`utils.py`)

Pattern-based text processing (no ML).

**Key Functions:**
- `extract_keywords(text, max_keywords=5)` - Stopword filtering, frequency sorting
- `classify_defect_type(text)` - Pattern matching (6 types: memory_leak, crash, performance, database, authentication, networking)
- `extract_components(text)` - Known component detection
- `extract_priority(text)` - Priority inference
- `extract_environment(text)` - OS/browser detection

### 4. Database (`database.py`)

MongoDB singleton management with 4 collections.

**Collections:**
- `query_history` - Audit trail of all RCA queries (6-month TTL)
- `team_patterns` - Pre-computed team metadata (1-hour TTL)
- `search_cache` - Session result caching (30-min TTL)
- `embeddings_cache` - Embedding vectors (24-hour TTL)

**Key Methods:**
- `save_query(query_data)` - Log query to history
- `save_query_feedback(query_id, feedback)` - Store user feedback
- `get_team_patterns(team_id)` - Fetch cached team data
- `compute_team_patterns(team_id)` - Compute from query_history

### 5. Embeddings (`embeddings.py`)

Azure OpenAI Ada-002 wrapper with caching.

**Key Methods:**
- `embed_text(text)` - Generate + cache embedding
- `embed_multiple(texts)` - Batch embedding
- `cosine_similarity(vec1, vec2)` - Vector similarity (0-1)

### 6. JIRA Client (`jira_client.py`)

REST API v3 wrapper with retry logic.

**Key Methods:**
- `search_jql(jql, max_results)` - Execute JQL query (100 results max)
- `get_issue(issue_key)` - Fetch single issue
- `validate_connection()` - Test connectivity

### 7. Analyzer (`analyzer.py`)

Prompt → structured analysis (pattern-based, no ML).

**Classes:**
- `PromptAnalyzer.analyze(summary, description)` - Extract defect_type, keywords, entities
- `JQLBuilder.build_jql(analysis, project_id)` - Generate intelligent JQL

**JQL Strategy:**
1. Keywords OR'd (up to 5)
2. Components AND'd (if identified)
3. Priority AND'd (if inferred)
4. Status = Closed/Resolved (prefer solved)
5. Project filter
6. ORDER BY updated DESC

### 8. Scorer (`scorer.py`)

Multi-signal ranking engine (5 signals).

**Signals:**
- **Semantic (30%):** Embedding cosine similarity
- **Field Match (20%):** Keywords in summary (0.8) vs description (0.4)
- **Metadata (15%):** Component match (direct + inferred + team pattern) + priority
- **Recency (20%):** Exponential decay, half-life 30 days, floor 0.2
- **Team Signal (15%):** Defect type frequency + component frequency + success rate + resolution speed

**Formula:** `score = weighted_sum(signals)`

### 9. Search Engine (`search.py`)

Orchestrates end-to-end flow.

**Key Methods:**
- `search(project_id, defect_summary, ...)` - Main entry point
- `save_feedback(query_id, feedback)` - Log user feedback

### 10. Routes (`routes.py`)

FastAPI endpoints.

**Endpoints:**
- `POST /jira-search/rca` - Search RCA
- `POST /jira-search/feedback` - Submit feedback
- `GET /jira-search/team-insights/{team_id}` - Team patterns
- `GET /jira-search/health` - Health check
- `GET /jira-search/config-summary` - Config info

---

## Usage Examples

### Basic Search

```python
from app.ets.jira_search import get_search_engine

engine = get_search_engine()
response = engine.search(
    project_id="VVE",
    defect_summary="React component crashes on file upload",
    defect_description="App fails with 'Out of memory' after selecting 500MB file",
    team_id="qa-frontend",
    limit=5
)

# Results ranked by score
for result in response.results:
    print(f"{result.rank}. {result.key}: {result.summary} ({result.total_score:.2f})")
```

### Via API

```bash
curl -X POST http://localhost:8000/jira-search/rca \
  -H "Content-Type: application/json" \
  -d '{
    "project_id": "VVE",
    "defect_summary": "Login fails with 401 error",
    "defect_description": "Users cannot authenticate after password reset",
    "team_id": "qa-auth",
    "limit": 5
  }'
```

### Team Insights

```python
response = engine.search(..., team_id="qa-frontend")

# View team patterns
insights_response = requests.get(
    "http://localhost:8000/jira-search/team-insights/qa-frontend"
)
insights = insights_response.json()

print(f"Team success rate: {insights['success_rate']:.1%}")
print(f"Defects fixed: {insights['defect_types_30d']}")
print(f"Components worked on: {insights['components_30d']}")
```

### Feedback (System Learning)

```python
# After user evaluates result
feedback = {
    "query_id": response.query_id,
    "result_key": "VVE-5432",
    "was_helpful": True,
    "found_solution": True,
    "notes": "Fixed immediately after applying the solution"
}

engine.save_feedback(response.query_id, feedback)
# Feedback saved to query_history
# Next query will use improved team_patterns
```

---

## Configuration

### Environment Variables

```bash
# JIRA
JIRA_BASE_URL=https://jira-aes.kp.org/rest/api/latest
JIRA_TOKEN=<bearer-token>

# MongoDB
MONGODB_URI=mongodb://localhost:27017

# Azure OpenAI
AZURE_OPENAI_API_KEY=<api-key>
AZURE_OPENAI_API_BASE=<endpoint-url>
```

### Programmatic Config

```python
from app.ets.jira_search.config import JiraRCAConfig

JiraRCAConfig.JIRA_PROJECT = "VVE"
JiraRCAConfig.CACHE_TTL_RESULTS_MINUTES = 30
JiraRCAConfig.SCORING_WEIGHTS["team_signal"] = 0.20  # Adjust weight
```

---

## MongoDB Schema

### query_history (Audit Trail)
```json
{
  "query_id": "abc-123",
  "team_id": "qa-frontend",
  "project_id": "VVE",
  "defect_type": "crash",
  "keywords": ["crash", "upload", "react"],
  "result_count": 23,
  "timestamp": "2026-06-24T10:30:00Z",
  "was_helpful": true,
  "found_solution": true
}
```

### team_patterns (Computed, 1-hour TTL)
```json
{
  "team_id": "qa-frontend",
  "defect_types_30d": {"crash": 5, "memory_leak": 3},
  "components_30d": {"Frontend": 5, "Cache": 3},
  "success_rate": 0.88,
  "avg_resolution_hours": 1.5,
  "total_queries_30d": 16,
  "helpful_queries_30d": 14,
  "expireAt": "2026-06-24T11:00:00Z"
}
```

---

## API Integration

### Mount Router in FastAPI App

```python
from fastapi import FastAPI
from app.ets.jira_search import rca_router

app = FastAPI()
app.include_router(rca_router)
```

### Try It Out

```bash
# Health check
curl http://localhost:8000/jira-search/health

# Search
curl -X POST http://localhost:8000/jira-search/rca \
  -H "Content-Type: application/json" \
  -d '{"project_id": "VVE", "defect_summary": "Test"}'

# Feedback
curl -X POST http://localhost:8000/jira-search/feedback \
  -H "Content-Type: application/json" \
  -d '{"query_id": "...", "result_key": "VVE-1234", "was_helpful": true}'
```

---

## Performance Characteristics

| Stage | Typical latency |
|-------|----------------|
| Jira JQL retrieval | 1–2 s |
| Embedding (cached) | ~100 ms |
| Scoring and reranking | ~500 ms |
| End-to-end target | < 4 s |

Embedding results are cached in Cosmos for 24 hours. JQL results are cached per session for 30 minutes.

---

## Troubleshooting

| Symptom | Check |
|---------|-------|
| 400 from Jira | Tier fallback engaged automatically; check `warnings` in response |
| 0 results | Filters may be too narrow; relax `statuses`, `priorities`, or date window |
| `candidate_pool_scanned: 0` | Jira returned no matches for the constructed JQL; widen prompt or remove filters |
| Auth failure | Verify `JIRA_TOKEN` via `/health` endpoint |
| Slow response | Check Cosmos connectivity and embedding cache hit rate via logs |

---


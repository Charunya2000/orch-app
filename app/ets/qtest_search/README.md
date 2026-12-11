# qTest Search

Testcase search backend over Mongo/Cosmos DB (`qtest_projects_v2`).

**Base URL:** `/api/qtest-search/search`  
**Collections:** `projects_meta` · `modules_tree` · `testcases_v2`

---

## Endpoints

### `GET /health`
Returns `{"status":"healthy","timestamp":"..."}`. Verifies config is present.

---

### `POST /` — Search testcases

```json
{
  "query": "login failure after renewal",
  "filters": {
    "project_ids": [484],
    "module_id": 318814,
    "status": ["Done"],
    "priority": ["High"],
    "tc_type": ["Regression"],
    "qtest_id": 2015932,
    "name": "renewal",
    "has_steps": true,
    "has_description": true
  },
  "limit": 25,
  "offset": 0
}
```

- `query` — free-text; leave blank to browse by filters only.
- `limit` — 1–500 (default 25).
- `project_ids` — array; first element used as project scope.
- `module_id` — filters by the selected module **and all its descendants** (subtree).
- `status`, `priority`, `tc_type` — array of strings; case-insensitive substring match (see valid values below).

**Valid filter values (as of current ingestion):**

| Filter | Values |
|--------|--------|
| `status` | `New` · `Done` · `In Progress` · `Broken` · `In Development` · `Not Automatable` · `Ready to Automate` · `Ready For Automation` · `Sunset` |
| `priority` | `Critical` · `High` · `Medium` · `Low` · `Urgent` · `Undecided` · `Not Yet Discussed` |
| `tc_type` | `Functional` · `Manual` · `Regression` · `UAT` · `Automation` · `End to End` |

> Priority uses substring matching: sending `"High"` matches both `"High"` and `"2-High"`.  
> Use `GET /projects/{project_id}/facets` to get the exact values for a specific project.

**Response shape:**
```json
{
  "query": "...",
  "limit": 25,
  "offset": 0,
  "total": 42,
  "results": [
    {
      "projectId": 484,
      "projectName": "Video Visits Evolution (VVE)",
      "moduleId": 318815,
      "moduleName": "Hardware Test",
      "qtestId": 2015932,
      "name": "TC_Login_After_Renewal",
      "status": "Done",
      "priority": "Medium",
      "tcType": "Regression",
      "breadcrumb": "VVE GR 4.7 / Hardware Test",
      "preview": "...",
      "score": 18.3,
      "matchedFields": ["name", "description"],
      "testSteps": []
    }
  ],
  "filters": { "projectId": 484, "moduleId": 318814, "status": ["Done"] }
}
```

---

### `GET /projects` — List projects

```
GET /projects?q=video&limit=100
```

Returns `{ "projects": [{ "projectId": 484, "name": "...", "testCaseCount": 1597, "moduleCount": 621 }] }`.

---

### `GET /projects/{project_id}/modules` — Browse module tree

```
GET /projects/484/modules                    ← root level (level=1)
GET /projects/484/modules?parent_id=318814   ← children of a module
```

Response: `{ "project_id": 484, "parent_id": null, "modules": [{ "qtestModuleId": 318814, "name": "VVE GR 4.7", "parentId": 126346, "level": 1 }] }`

> Root modules have `level=1`. Their `parentId` points to the qTest project-root container which is not ingested — do **not** rely on `parentId=null` to detect root level; use `level=1`.

---

### `GET /projects/{project_id}/facets` — Filter dropdown values

```
GET /projects/484/facets
```

Returns the actual distinct values stored for a project — use this to populate UI dropdowns:

```json
{
  "project_id": 484,
  "status": ["Done", "New", "Sunset"],
  "priority": ["High", "Low", "Medium", "Urgent"],
  "tc_type": ["Functional", "Regression"]
}
```

---

### `GET /testcases/{project_id}/{qtest_id}` — Fetch single testcase

```
GET /testcases/484/2015932
```

Returns full testcase document or `404`.

---

## Notes

- **Module filter is subtree-inclusive** — selecting a parent module returns test cases from all descendant modules, not just direct children.
- **Candidate cap** — Mongo query is limited to 1500 docs before ranking; categorical filters (`status`, `priority`, `tc_type`) are pushed into the Mongo query to prevent the cap from hiding filtered results.
- **Inline facets** — facet tokens can be embedded in the query string: `project:484 status:done priority:high login renewal`. Recognized tokens are stripped from free text and applied as filters.


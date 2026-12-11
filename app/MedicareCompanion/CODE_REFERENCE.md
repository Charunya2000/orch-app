# Medicare Companion — Code Reference & File Guide

> **Companion document.** This is the technical, file-by-file counterpart to the *Medicare Companion — Tool Summary & Benefits* overview. Where the overview explains **what the tool does and why it's useful**, this document explains **how the code is organized**, what every file does, and links directly to each file so a reviewer can jump straight to the source while the author is away.
>
> All paths are relative to the repository root and point at files under [app/MedicareCompanion/](app/MedicareCompanion). Line-anchored links point at notable definitions.

---

## 1. How the pieces fit together

At runtime the tool is a **FastAPI router** that fans out to several independent data pipelines and merges their results into one well-structured LLM prompt:

1. **Documentation retrieval (RAG)** — Azure AI Search indexes built from crawled Medicare content (Searchlight, KPIF, PRO, offshore).
2. **Member data retrieval** — live MBE Oracle DB lookups (HCFA + PEP + BEQ), merged in Python.
3. **Election-period job-aid enrichment** — contract-aware assembly of the enrollment job aids + decision trees.
4. **Job tracking & audit** — MongoDB-backed background-job store with step messages and structured audit.

Everything else in the folder is **supporting tooling**: crawlers/scrapers that gather the documentation, `process_*`/`index_*` scripts that build the search indexes, and the **Job Aids** subfolder that converts source PDFs/CSVs/Excel into the AI-readable JSON/flat-text artifacts the runtime consumes.

```
Question ─▶ router.py ─┬─▶ medicare_search.py ───▶ Searchlight index (docs)
                       ├─▶ member_db.py ─────────▶ MBE Oracle (HCFA/PEP/BEQ)
                       ├─▶ election_period_context.py ─▶ Job Aids/*.json + *_Flat.txt
                       │                                └─▶ ep_tool_poc.py ─▶ Election Period Tool .xlsm
                       └─▶ job_store.py ─────────▶ MongoDB (status, messages, audit)
                                │
                                └─▶ _llm.py ─────▶ KP LLM Nexus (gpt-4o)
```

---

## 2. Runtime core (request path)

These files run on every request (or when a member/election-period question warrants).

### [router.py](app/MedicareCompanion/router.py)
The FastAPI entrypoint and orchestrator. Exposes the Medicare Companion route, creates a background job, resolves the member, runs the two-pass Searchlight retrieval, optionally builds the election-period enrichment block, assembles the final tagged message, calls the LLM, strips "thinking", and completes the job with a structured audit.
- **Pipeline imports** are grouped near the top so the three data sources are obvious at a glance.
- **Debug helpers** — `_debug_enabled()`, `_debug_file_path()`, and `_dbg()` emit labeled, untruncated debug blocks to stderr and (optionally) to a file via `MEDICARE_DEBUG` / `MEDICARE_DEBUG_FILE`.
- **Prompt structure** — member data, retrieved documentation, interim analysis, the election-period job aids, and the question are each fenced in their own XML-style tags so the model never confuses a source with reasoning.
- **CLI** — `--serve` (FastAPI on :8111), `--cli` (interactive), `--debug`, `--debug-file`, `--debug-query`.

### [member_db.py](app/MedicareCompanion/member_db.py)
Live member data from the **MBE Oracle** database. The three source systems are queried **independently and merged in Python** so a member present in only one system still returns everything available.
- `HCFA_QUERY` — membership profile (`MP_*`), from `sc_base.*`.
- `PEP_QUERY` — enrollment request (`pep_application_data_*`), latest-per-MRN.
- `BEQ_QUERY` — CMS Batch Eligibility Query response (`BEQ_Response_*`), incl. Part A/B/D dates, LIS subsidy, and the prior-Part-D indicator (`prior_part_cd_ind` → `beq_response_prior_part_d_ind`).
- `COLUMN_DESCRIPTIONS` — human-readable field descriptions kept out of the SQL and re-attached as `<column>_rag_context` so the LLM can interpret each value.
- `get_member_data(member_id)` — detects MRN vs. MBI, runs all three queries, merges, stringifies dates, and returns the enriched dict.

### [medicare_search.py](app/MedicareCompanion/medicare_search.py)
The primary **RAG retrieval** layer. Runs hybrid (vector + keyword) search against the Searchlight index `medicare-companion-searchlight-001` and returns ranked documentation for a query. Logs which search endpoint/index it's bound to so an empty result from a misconfigured environment is obvious.

### [election_period_context.py](app/MedicareCompanion/election_period_context.py)
**Pipeline 3.** Detects election-period questions and assembles a single contract-aware reference block from the Job-Aid artifacts, plus a structured audit trail. Never hard-aborts.
- `is_election_period_question(prompt)` — literal `"election period"` trigger (centralized for a future dynamic classifier).
- `resolve_contract(member_data)` — reconciles the HCFA/MP and PEP contract numbers (`matched` / `single_source` / `mismatch` / `missing`).
- `lookup_contract_record(contract)` — matches the contract in `MA_Contract_Directory.json`, pulling the full row incl. green/red `Highlight`.
- `build_enrichment(member_data)` — emits the block in fixed order (Attestation Quick Guide → SEP Reason Code Matrix → MA OEP Job Aid → contract lookup → MA OEP Decision Tree → U-P-S Job Aid → U-P-S Decision Tree) and the audit dict. Always advises verifying via the official **EP Tool**.

### [job_store.py](app/MedicareCompanion/job_store.py)
MongoDB CRUD for **agentic background-job tracking** (DB `team-medicare-companion-db`, collection `background_jobs`). Provides `create_job`, `add_message` (step messages), `complete_job` (accepts arbitrary nested result incl. the election-period audit), `fail_job`, `get_job`, `get_chat_history`. The job document shape is documented at the top of the file.

### [_llm.py](app/MedicareCompanion/_llm.py)
Thin **LLM client** wrapper around the KP LLM Nexus completions endpoint, with small LangChain-compatible message classes (`SystemMessage`, `HumanMessage`, `AIMessage`). This is where `invoke_llm(...)` calls out to the model (gpt-4o family).

### [__init__.py](app/MedicareCompanion/__init__.py)
Package marker (empty) — makes `app.MedicareCompanion` importable.

---

## 3. Member-lookup index (secondary, natural-language member search)

An alternate way to find members via Azure AI Search (distinct from the live Oracle path in `member_db.py`).

### [synthetic_data.py](app/MedicareCompanion/synthetic_data.py)
Loads synthetic/test member records from Azure Blob Storage (`synthetic_members.json`), keyed by MRN. Used for testing the member path without hitting Oracle.

### [index_members.py](app/MedicareCompanion/index_members.py)
Creates and populates the Azure AI Search index `medicare-companion-members-001` — one document per member (flattened text + vector embedding) for hybrid MRN/description search. CLI: `--test` dry-run vs. real create+upload.

### [search_members.py](app/MedicareCompanion/search_members.py)
Searches the member index. Key design: it **extracts the MRN and uses it as an exact filter** while using the natural-language remainder as the ranked search text — avoiding the failure mode where enrollment-heavy docs outrank the correct MRN.

### [synthetic_members.json](app/MedicareCompanion/synthetic_members.json)
The synthetic member dataset consumed by `synthetic_data.py` / `index_members.py`.

---

## 4. Documentation ingestion (build the RAG indexes)

Four documentation sources follow the same **crawl → scrape → process/index → search** pattern. Each source has its own crawler, scraper, content JSON, and (where present) search module.

### Searchlight (primary docs)
- [searchlight_crawler.py](app/MedicareCompanion/searchlight_crawler.py) — discovers Searchlight/DLP links (Selenium + BeautifulSoup).
- [searchlight_scraper.py](app/MedicareCompanion/searchlight_scraper.py) — fetches page content → [searchlight_content.json](app/MedicareCompanion/searchlight_content.json).
- [process_searchlight.py](app/MedicareCompanion/process_searchlight.py) — cleans, chunks, embeds, and uploads to the Searchlight index.
- [refresh_index.py](app/MedicareCompanion/refresh_index.py) — **non-interactive end-to-end refresh** (crawl → scrape → index) with proper exit codes for a Kubernetes CronJob; reindexes in place and re-applies the title-boost scoring profile.
- Backups / link maps: [searchlight_content.backup_20260803_161036.json](app/MedicareCompanion/searchlight_content.backup_20260803_161036.json), [crawl_Searchlight_links.json](app/MedicareCompanion/crawl_Searchlight_links.json), [all_navigation_links.txt](app/MedicareCompanion/all_navigation_links.txt), and raw captures [raw_whxdata_brsdata.js](app/MedicareCompanion/raw_whxdata_brsdata.js) / [raw_whxdata_projectsettings.js](app/MedicareCompanion/raw_whxdata_projectsettings.js).

### KPIF
- [kpif_crawler.py](app/MedicareCompanion/kpif_crawler.py), [kpif_scraper.py](app/MedicareCompanion/kpif_scraper.py) → [kpif_content.json](app/MedicareCompanion/kpif_content.json)
- [process_kpif.py](app/MedicareCompanion/process_kpif.py) — builds index `medicare-companion-kpif-001`.
- [kpif_search.py](app/MedicareCompanion/kpif_search.py) — hybrid retrieval against the KPIF index (mirrors `medicare_search.py`).
- Link map: [crawl_kpif_links.json](app/MedicareCompanion/crawl_kpif_links.json).

### PRO
- [pro_crawler.py](app/MedicareCompanion/pro_crawler.py), [pro_scraper.py](app/MedicareCompanion/pro_scraper.py) → [pro_content.json](app/MedicareCompanion/pro_content.json)
- [process_pro.py](app/MedicareCompanion/process_pro.py) — builds index `medicare-companion-pro-001`.
- [pro_search.py](app/MedicareCompanion/pro_search.py) — hybrid retrieval against the PRO index.
- Link map: [crawl_pro_links.json](app/MedicareCompanion/crawl_pro_links.json).

### Offshore
- [offshore_crawler.py](app/MedicareCompanion/offshore_crawler.py), [offshore_scraper.py](app/MedicareCompanion/offshore_scraper.py) → [offshore_content.json](app/MedicareCompanion/offshore_content.json)
- [process_offshore.py](app/MedicareCompanion/process_offshore.py) — builds the offshore index.
- Link map: [crawl_offshore_links.json](app/MedicareCompanion/crawl_offshore_links.json).

---

## 5. Diagnostics & tests

- [check_index.py](app/MedicareCompanion/check_index.py) — quick diagnostic: verifies index existence, document count, and uploads one test doc.
- [test_search.py](app/MedicareCompanion/test_search.py) — sanity check that MRN-only search returns the correct member.
- [logs.txt](app/MedicareCompanion/logs.txt) — captured run log.
- [scratch.md](app/MedicareCompanion/scratch.md) — working notes.

---

## 6. Job Aids — source docs → AI-readable artifacts

The [Job Aids/](app/MedicareCompanion/Job%20Aids) subfolder holds the enrollment job aids, the scripts that convert their source PDFs/CSVs into JSON/flat-text, and the generated artifacts that `election_period_context.py` consumes at runtime.

### Ingestion scripts (source → JSON/flat-text)
- [attestation_guide_to_json.py](app/MedicareCompanion/Job%20Aids/attestation_guide_to_json.py) — extracts `Attestation Quick Guide.pdf` (word-coordinate extraction, nearest-anchor code assignment) → [Attestation_Quick_Guide.json](app/MedicareCompanion/Job%20Aids/Attestation_Quick_Guide.json).
- [sep_matrix_to_json.py](app/MedicareCompanion/Job%20Aids/sep_matrix_to_json.py) — `SEP Reason Code Matrix(Sheet1).csv` → [SEP_Reason_Code_Matrix.json](app/MedicareCompanion/Job%20Aids/SEP_Reason_Code_Matrix.json) (splits code from qualifier, repairs mojibake).
- [ma_oep_jobaid_to_json.py](app/MedicareCompanion/Job%20Aids/ma_oep_jobaid_to_json.py) — `Book 1(MA OEP Job Aid).csv` → [MA_OEP_Job_Aid.json](app/MedicareCompanion/Job%20Aids/MA_OEP_Job_Aid.json).
- [ups_sep_jobaid_to_json.py](app/MedicareCompanion/Job%20Aids/ups_sep_jobaid_to_json.py) — `Book 1(U-P-S SEP Job Aid).csv` → [UPS_SEP_Job_Aid.json](app/MedicareCompanion/Job%20Aids/UPS_SEP_Job_Aid.json) (pivots the matrix into U-SEP / P-SEP / S-SEP).
- [decision_tree_to_json.py](app/MedicareCompanion/Job%20Aids/decision_tree_to_json.py) — generalized builder: Nodes/Branches CSVs → an AI-readable decision-tree graph JSON **plus** a flattened zero-traversal `_Flat.txt`. Handles both the MA OEP and U-P-S trees; uses `io.StringIO` for multi-line CSV cells.
- [pdf_contract_to_json.py](app/MedicareCompanion/Job%20Aids/pdf_contract_to_json.py) — extracts `MA Contract Directory.pdf`, reading both text coordinates and vector fill rectangles to preserve each row's **green/red** highlight → [MA_Contract_Directory.json](app/MedicareCompanion/Job%20Aids/MA_Contract_Directory.json).
- [contract_to_csv.py](app/MedicareCompanion/Job%20Aids/contract_to_csv.py) — normalizes loosely-formatted contract data into CSV.
- [csv_to_json.py](app/MedicareCompanion/Job%20Aids/csv_to_json.py) — generic column-oriented CSV → JSON (e.g. the Election Period Hierarchy) → [Election_Period_Hierarchy.json](app/MedicareCompanion/Job%20Aids/Election_Period_Hierarchy.json).

### Generated artifacts (consumed at runtime)
- [MA_OEP_Decision_Tree.json](app/MedicareCompanion/Job%20Aids/MA_OEP_Decision_Tree.json) / [MA_OEP_Decision_Tree_Flat.txt](app/MedicareCompanion/Job%20Aids/MA_OEP_Decision_Tree_Flat.txt)
- [UPS_SEP_Decision_Tree.json](app/MedicareCompanion/Job%20Aids/UPS_SEP_Decision_Tree.json) / [UPS_SEP_Decision_Tree_Flat.txt](app/MedicareCompanion/Job%20Aids/UPS_SEP_Decision_Tree_Flat.txt)
- [Attestation_Quick_Guide.json](app/MedicareCompanion/Job%20Aids/Attestation_Quick_Guide.json), [SEP_Reason_Code_Matrix.json](app/MedicareCompanion/Job%20Aids/SEP_Reason_Code_Matrix.json), [MA_OEP_Job_Aid.json](app/MedicareCompanion/Job%20Aids/MA_OEP_Job_Aid.json), [UPS_SEP_Job_Aid.json](app/MedicareCompanion/Job%20Aids/UPS_SEP_Job_Aid.json)
- [MA_Contract_Directory.json](app/MedicareCompanion/Job%20Aids/MA_Contract_Directory.json) / [MA_Contract_Directory.txt](app/MedicareCompanion/Job%20Aids/MA_Contract_Directory.txt)

### Election Period Tool (Excel calculator)
- [Election Period Tool v62 - Copy.xlsm](app/MedicareCompanion/Job%20Aids/Election%20Period%20Tool%20v62%20-%20Copy.xlsm) — the authoritative Excel calculator. Its logic is **native Excel formulas** (a date/IF cascade), not VBA math.
- [ep_tool_poc.py](app/MedicareCompanion/Job%20Aids/ep_tool_poc.py) — **standalone, server-friendly** recalculation of that workbook using the `formulas` library (no Excel, no COM). Writes the H-column inputs (DOB → `H4`, Part A/B/D → `H6/H7/H8`, KP Receipt → `H10`, Effective Date → `H11`, Group Stamp → `H12`, Marx flags → `H13/H15/H17`, Eff Date of Part D per Marx → merged `L13`), recalculates, and reads the output (currently the first row only: elected effective date `J6` + result `L6`). Exposes `run_election_period_tool(inputs) -> list[dict]` for later integration and a CLI (`--inputs`, `--json`).

> **Dependencies for the EP Tool PoC:** `formulas` + `openpyxl`. Note there are two virtualenvs in the repo (`venv` and `.venv`); these packages are installed in **`venv`**.

---

## 7. Where to start reading

| If you want to understand… | Start here |
|---|---|
| The end-to-end request flow | [router.py](app/MedicareCompanion/router.py) |
| How member data is fetched & merged | [member_db.py](app/MedicareCompanion/member_db.py) |
| How docs are retrieved for RAG | [medicare_search.py](app/MedicareCompanion/medicare_search.py) |
| The election-period enrichment + audit | [election_period_context.py](app/MedicareCompanion/election_period_context.py) |
| The Excel EP Tool replicated in Python | [ep_tool_poc.py](app/MedicareCompanion/Job%20Aids/ep_tool_poc.py) |
| How the search indexes are built/refreshed | [process_searchlight.py](app/MedicareCompanion/process_searchlight.py), [refresh_index.py](app/MedicareCompanion/refresh_index.py) |
| How job aids become AI-readable data | [Job Aids/](app/MedicareCompanion/Job%20Aids) ingestion scripts (§6) |

"""
GitHub Actions API client for CI/CD Assistant.
Fetches build data, logs, and job details from GitHub Enterprise.
Provides LLM-powered analysis of build failures using Azure OpenAI O3.
"""

import json
import logging
import re
import requests
import zipfile
import io
from typing import Dict, Any, Optional, List
from openai import AzureOpenAI
from app.config import Config

logger = logging.getLogger(__name__)
global_config = Config()


# ======================================================================== #
# Log Processing Helpers
# ======================================================================== #

def extract_error_section(log_text: str, max_lines: int = 150) -> str:
    """
    Intelligently extract the most relevant error portion from GHA logs.
    Looks for error markers, tracebacks, and the failing step context.
    """
    if not log_text:
        return ""

    lines = log_text.split("\n")

    # Markers that indicate important error context
    error_markers = [
        "##[error]", "Error:", "ERROR:", "FAILED", "RuntimeError",
        "Traceback", "Exception", "fatal:", "FATAL", "exit code 1",
        "Process completed with exit code", "raise ", "failed with",
        "Error in", "Cannot", "denied", "unauthorized", "timeout",
        "connection refused", "not found", "No such file",
    ]

    # Find lines with error markers and grab context around them
    error_line_indices = []
    for i, line in enumerate(lines):
        if any(marker.lower() in line.lower() for marker in error_markers):
            error_line_indices.append(i)

    if not error_line_indices:
        # No explicit errors found — return last N lines
        return "\n".join(lines[-max_lines:])

    # Build context: 5 lines before first error, everything through last error + 5 lines after
    start = max(0, error_line_indices[0] - 5)
    end = min(len(lines), error_line_indices[-1] + 6)

    error_section = lines[start:end]

    # If still too long, trim from the middle keeping start and end
    if len(error_section) > max_lines:
        half = max_lines // 2
        error_section = error_section[:half] + ["... (truncated) ..."] + error_section[-half:]

    return "\n".join(error_section)


def build_failure_context(investigate_result: Dict[str, Any]) -> str:
    """
    Build a structured failure context string from investigate_build() result.
    This becomes the main input for LLM analysis.
    """
    run = investigate_result.get("workflow_run", {})
    jobs = investigate_result.get("jobs", [])
    failed_steps = investigate_result.get("failed_steps", [])
    log_text = investigate_result.get("job_logs", "")

    # Build concise context
    parts = []
    parts.append(f"=== BUILD FAILURE REPORT ===")
    parts.append(f"Repository: {run.get('name', 'unknown')}")
    parts.append(f"Branch: {run.get('branch', 'unknown')}")
    parts.append(f"Commit: {run.get('commit_sha', 'unknown')[:7]} - {run.get('commit_message', '')}")
    parts.append(f"Status: {run.get('conclusion', 'unknown')}")
    parts.append(f"Started: {run.get('run_started_at', 'unknown')}")
    parts.append(f"Run URL: {run.get('html_url', '')}")

    # All jobs overview
    parts.append(f"\n=== JOBS OVERVIEW ({len(jobs)} total) ===")
    for job in jobs:
        status_icon = "✅" if job.get("conclusion") == "success" else "❌" if job.get("conclusion") == "failure" else "⏭️"
        parts.append(f"{status_icon} {job['name']}: {job.get('conclusion', job.get('status', 'unknown'))}")

        # Show steps for failed jobs
        if job.get("conclusion") == "failure":
            for step in job.get("steps", []):
                step_icon = "  ✅" if step.get("conclusion") == "success" else "  ❌" if step.get("conclusion") == "failure" else "  ⏭️"
                parts.append(f"  {step_icon} Step {step['number']}: {step['name']} → {step.get('conclusion', 'unknown')}")

    # Failed steps summary
    if failed_steps:
        parts.append(f"\n=== FAILED STEPS ===")
        for fs in failed_steps:
            parts.append(f"Job: {fs['job_name']} | Step #{fs['step_number']}: {fs['step_name']}")

    # Error logs
    if log_text:
        error_excerpt = extract_error_section(log_text)
        parts.append(f"\n=== ERROR LOG EXCERPT ===")
        parts.append(error_excerpt)

    # Recent commits (full list for reference)
    recent_commits = investigate_result.get("recent_commits", [])
    if recent_commits:
        parts.append(f"\n=== RECENT COMMITS (last {len(recent_commits)}) ===")
        for c in recent_commits:
            parts.append(f"  {c['sha']} | {c['author']} | {c['message']}")

    # Relevant commits with diffs (filtered by relevance score)
    relevant = investigate_result.get("relevant_commits", [])
    if relevant:
        parts.append(f"\n=== RELEVANT COMMITS FOR DEBUGGING ({len(relevant)}) ===")
        for rc in relevant:
            score = rc.get('_relevance_score', '?')
            parts.append(f"  [{score}] {rc.get('sha','')} | {rc.get('author','')} | {rc.get('message','')[:80]}")
            for f in rc.get("files_changed", []):
                parts.append(f"    {f['status']}: {f['filename']}")
                if f.get("patch"):
                    parts.append(f"      {f['patch'][:400]}")

    # Trigger commit diff
    trigger_detail = investigate_result.get("trigger_commit_details")
    if trigger_detail:
        parts.append(f"\n=== TRIGGER COMMIT DIFF ({trigger_detail['sha']}) ===")
        parts.append(f"Message: {trigger_detail['message']}")
        stats = trigger_detail.get('stats', {})
        parts.append(f"Changes: +{stats.get('additions',0)} -{stats.get('deletions',0)}")
        for f in trigger_detail.get("files_changed", []):
            parts.append(f"  {f['status']}: {f['filename']}")
            if f.get("patch"):
                parts.append(f"    {f['patch'][:300]}")

    # Version files
    version_files = investigate_result.get("version_files", {})
    if version_files:
        parts.append(f"\n=== VERSION FILES ===")
        for fname, content in version_files.items():
            # Show just the version-related lines, not the whole file
            relevant = []
            for line in content.split("\n"):
                ll = line.lower()
                if any(kw in ll for kw in ["version", "name", "__version__"]):
                    relevant.append(line.strip())
            if relevant:
                parts.append(f"  {fname}: {' | '.join(relevant[:5])}")

    return "\n".join(parts)


# ======================================================================== #
# Commit Relevance Filtering
# ======================================================================== #

# Patterns that indicate a commit is likely just a version bump / boilerplate
_VERSION_ONLY_PATTERNS = re.compile(
    r"^(bump|version|release|chore\(release\)|update.*version|v?\d+\.\d+|merge branch|merge pull request)",
    re.IGNORECASE,
)

# File extensions considered meaningful source code
_CODE_EXTENSIONS = {
    ".py", ".java", ".js", ".ts", ".jsx", ".tsx", ".go", ".rs",
    ".cs", ".rb", ".sh", ".yml", ".yaml", ".json", ".xml",
    ".tf", ".hcl", ".groovy", ".gradle", ".kt", ".swift",
    ".dockerfile", ".toml", ".cfg", ".ini",
}


def score_commit_relevance(
    commit_detail: Dict[str, Any],
    error_keywords: List[str] = None,
) -> float:
    """
    Score a commit 0.0-1.0 for debugging relevance.
    High = likely related to failure. Low = skip (version bump, merge commit).
    """
    score = 0.0
    msg = commit_detail.get("message", "")
    files = commit_detail.get("files_changed", [])

    is_version_only_msg = bool(_VERSION_ONLY_PATTERNS.match(msg.split("\n")[0]))

    if error_keywords:
        msg_lower = msg.lower()
        keyword_hits = sum(1 for kw in error_keywords if kw.lower() in msg_lower)
        score += min(keyword_hits * 0.15, 0.3)

    code_file_count = 0
    version_file_count = 0
    version_only_names = {"setup.py", "setup.cfg", "pyproject.toml", "pom.xml",
                          "package.json", "version.py", "__version__.py",
                          "build.gradle", "build.gradle.kts", "Cargo.toml"}

    for f in files:
        fname = f.get("filename", "")
        ext = "." + fname.rsplit(".", 1)[-1] if "." in fname else ""
        base = fname.rsplit("/", 1)[-1] if "/" in fname else fname
        if base.lower() in version_only_names:
            version_file_count += 1
        elif ext.lower() in _CODE_EXTENSIONS:
            code_file_count += 1
        elif fname.lower() in {"dockerfile", "makefile", "jenkinsfile"}:
            code_file_count += 1

    if code_file_count > 0:
        score += 0.4
    if version_file_count > 0 and code_file_count == 0 and is_version_only_msg:
        score -= 0.3  # penalize pure version bumps

    stats = commit_detail.get("stats", {})
    total_changes = stats.get("additions", 0) + stats.get("deletions", 0)
    if total_changes > 5:
        score += 0.2
    elif total_changes > 0:
        score += 0.1

    return max(0.0, min(1.0, score))


def filter_relevant_commits(
    commits: List[Dict[str, Any]],
    commit_details_list: List[Dict[str, Any]],
    error_keywords: List[str] = None,
    min_score: float = 0.2,
    max_commits: int = 3,
) -> List[Dict[str, Any]]:
    """
    From recent commits + details, return only debugging-relevant ones.
    Returns up to max_commits sorted by relevance descending.
    """
    scored = []
    for detail in commit_details_list:
        s = score_commit_relevance(detail, error_keywords)
        if s >= min_score:
            detail["_relevance_score"] = round(s, 2)
            scored.append(detail)

    scored.sort(key=lambda x: x.get("_relevance_score", 0), reverse=True)
    return scored[:max_commits]


class GitHubActionsClient:
    """Client to interact with GitHub Enterprise Actions API."""

    def __init__(self, token: str = None, base_url: str = None):
        self.token = token or global_config.GITHUB_ENTERPRISE_TOKEN
        self.base_url = (base_url or global_config.GITHUB_ENTERPRISE_URL).rstrip("/")
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"
        }

    # ------------------------------------------------------------------ #
    # URL Parsing
    # ------------------------------------------------------------------ #
    @staticmethod
    def parse_github_actions_url(url: str) -> Dict[str, str]:
        """
        Parse a GitHub Actions URL into components.

        Supports:
          - https://github.kp.org/HPTS/orchestration-app-api/actions/runs/2382729
          - https://github.kp.org/HPTS/orchestration-app-api/actions/runs/2382729/job/18508998

        Returns dict with keys: owner, repo, run_id, job_id (optional)
        """
        pattern = (
            r"https?://[^/]+/(?P<owner>[^/]+)/(?P<repo>[^/]+)"
            r"/actions/runs/(?P<run_id>\d+)"
            r"(?:/job/(?P<job_id>\d+))?"
        )
        match = re.match(pattern, url)
        if not match:
            raise ValueError(f"Invalid GitHub Actions URL: {url}")

        return {
            "owner": match.group("owner"),
            "repo": match.group("repo"),
            "run_id": match.group("run_id"),
            "job_id": match.group("job_id"),  # None if not present
        }

    # ------------------------------------------------------------------ #
    # API Calls
    # ------------------------------------------------------------------ #
    def _get(self, endpoint: str, stream: bool = False) -> requests.Response:
        """Make authenticated GET request."""
        url = f"{self.base_url}{endpoint}"
        response = requests.get(url, headers=self.headers, stream=stream, timeout=30)
        response.raise_for_status()
        return response

    def get_workflow_run(self, owner: str, repo: str, run_id: str) -> Dict[str, Any]:
        """Get workflow run details (status, conclusion, timing, trigger)."""
        resp = self._get(f"/repos/{owner}/{repo}/actions/runs/{run_id}")
        data = resp.json()
        return {
            "run_id": data["id"],
            "name": data.get("name"),
            "status": data["status"],             # queued, in_progress, completed
            "conclusion": data.get("conclusion"),  # success, failure, cancelled, etc.
            "event": data.get("event"),            # push, pull_request, etc.
            "branch": data.get("head_branch"),
            "commit_sha": data.get("head_sha"),
            "commit_message": data.get("head_commit", {}).get("message"),
            "created_at": data.get("created_at"),
            "updated_at": data.get("updated_at"),
            "run_started_at": data.get("run_started_at"),
            "html_url": data.get("html_url"),
            "workflow_id": data.get("workflow_id"),
            "run_attempt": data.get("run_attempt"),
            "raw": data,  # keep full payload for LLM analysis
        }

    def get_jobs_for_run(self, owner: str, repo: str, run_id: str) -> list:
        """Get all jobs in a workflow run with step-level detail."""
        resp = self._get(f"/repos/{owner}/{repo}/actions/runs/{run_id}/jobs")
        data = resp.json()
        jobs = []
        for job in data.get("jobs", []):
            steps = []
            for step in job.get("steps", []):
                steps.append({
                    "name": step["name"],
                    "status": step["status"],
                    "conclusion": step.get("conclusion"),
                    "number": step["number"],
                    "started_at": step.get("started_at"),
                    "completed_at": step.get("completed_at"),
                })
            jobs.append({
                "job_id": job["id"],
                "name": job["name"],
                "status": job["status"],
                "conclusion": job.get("conclusion"),
                "started_at": job.get("started_at"),
                "completed_at": job.get("completed_at"),
                "steps": steps,
                "runner_name": job.get("runner_name"),
                "labels": job.get("labels", []),
            })
        return jobs

    def get_job_details(self, owner: str, repo: str, job_id: str) -> Dict[str, Any]:
        """Get details for a specific job."""
        resp = self._get(f"/repos/{owner}/{repo}/actions/jobs/{job_id}")
        return resp.json()

    def get_job_logs(self, owner: str, repo: str, job_id: str) -> str:
        """
        Download logs for a specific job.
        Returns raw log text (GitHub redirects to a temporary URL).
        """
        url = f"{self.base_url}/repos/{owner}/{repo}/actions/jobs/{job_id}/logs"
        # GitHub returns 302 redirect to log download
        resp = requests.get(
            url,
            headers=self.headers,
            allow_redirects=True,
            timeout=60,
        )
        resp.raise_for_status()
        return resp.text

    def get_run_logs_zip(self, owner: str, repo: str, run_id: str) -> Dict[str, str]:
        """
        Download full run logs as ZIP, extract and return as dict of {filename: content}.
        """
        url = f"{self.base_url}/repos/{owner}/{repo}/actions/runs/{run_id}/logs"
        resp = requests.get(
            url,
            headers=self.headers,
            allow_redirects=True,
            stream=True,
            timeout=120,
        )
        resp.raise_for_status()

        logs = {}
        with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
            for name in z.namelist():
                with z.open(name) as f:
                    logs[name] = f.read().decode("utf-8", errors="replace")
        return logs

    # ------------------------------------------------------------------ #
    # Source Code & Commit Inspection
    # ------------------------------------------------------------------ #

    def get_recent_commits(self, owner: str, repo: str, branch: str = "main",
                           count: int = 5) -> List[Dict[str, Any]]:
        """Get recent commits on a branch."""
        resp = self._get(f"/repos/{owner}/{repo}/commits?sha={branch}&per_page={count}")
        commits = []
        for c in resp.json():
            commits.append({
                "sha": c["sha"][:7],
                "full_sha": c["sha"],
                "message": c["commit"]["message"].split("\n")[0],  # first line
                "author": c["commit"]["author"]["name"],
                "date": c["commit"]["author"]["date"],
                "url": c.get("html_url", ""),
            })
        return commits

    def get_commit_details(self, owner: str, repo: str, sha: str) -> Dict[str, Any]:
        """Get full commit details including changed files."""
        resp = self._get(f"/repos/{owner}/{repo}/commits/{sha}")
        data = resp.json()
        files_changed = []
        for f in data.get("files", []):
            files_changed.append({
                "filename": f["filename"],
                "status": f["status"],         # added, modified, removed
                "additions": f["additions"],
                "deletions": f["deletions"],
                "patch": f.get("patch", "")[:500],  # truncate large diffs
            })
        return {
            "sha": data["sha"][:7],
            "message": data["commit"]["message"],
            "author": data["commit"]["author"]["name"],
            "date": data["commit"]["author"]["date"],
            "stats": data.get("stats", {}),
            "files_changed": files_changed,
        }

    def get_file_content(self, owner: str, repo: str, path: str,
                         ref: str = "main") -> Optional[str]:
        """
        Get content of a file from the repo (e.g. setup.py, pyproject.toml).
        Returns decoded text content or None if not found.
        """
        try:
            resp = self._get(f"/repos/{owner}/{repo}/contents/{path}?ref={ref}")
            data = resp.json()
            if data.get("encoding") == "base64":
                import base64
                return base64.b64decode(data["content"]).decode("utf-8", errors="replace")
            return data.get("content", "")
        except Exception:
            return None

    def get_version_files(self, owner: str, repo: str,
                          ref: str = "main") -> Dict[str, Optional[str]]:
        """
        Fetch common version-defining files: setup.py, pyproject.toml, setup.cfg, pom.xml, package.json.
        Returns dict of {filename: content_or_None}.
        """
        version_files = ["setup.py", "pyproject.toml", "setup.cfg", "pom.xml", "package.json"]
        result = {}
        for vf in version_files:
            content = self.get_file_content(owner, repo, vf, ref=ref)
            if content is not None:
                result[vf] = content
        return result

    # ------------------------------------------------------------------ #
    # High-Level: Get Everything for Investigation
    # ------------------------------------------------------------------ #
    def investigate_build(self, url: str = None, owner: str = None,
                          repo: str = None, run_id: str = None,
                          job_id: str = None) -> Dict[str, Any]:
        """
        One-call investigation: provide a URL or individual params.
        Returns structured data ready for LLM analysis.
        """
        if url:
            parsed = self.parse_github_actions_url(url)
            owner = parsed["owner"]
            repo = parsed["repo"]
            run_id = parsed["run_id"]
            job_id = parsed.get("job_id") or job_id

        result = {
            "workflow_run": self.get_workflow_run(owner, repo, run_id),
            "jobs": self.get_jobs_for_run(owner, repo, run_id),
            "failed_steps": [],
            "job_logs": None,
        }

        # Identify failed jobs/steps
        for job in result["jobs"]:
            if job["conclusion"] == "failure":
                for step in job["steps"]:
                    if step["conclusion"] == "failure":
                        result["failed_steps"].append({
                            "job_name": job["name"],
                            "job_id": job["job_id"],
                            "step_name": step["name"],
                            "step_number": step["number"],
                        })

        # If a specific job_id is given, or we found a single failed job, grab its logs
        target_job_id = job_id
        if not target_job_id and len(result["failed_steps"]) == 1:
            target_job_id = str(result["failed_steps"][0]["job_id"])

        if target_job_id:
            try:
                result["job_logs"] = self.get_job_logs(owner, repo, target_job_id)
            except Exception as e:
                result["job_logs"] = f"Failed to retrieve logs: {str(e)}"

        # Attach source context: recent commits + version files
        try:
            branch = result["workflow_run"].get("branch", "main")
            result["recent_commits"] = self.get_recent_commits(owner, repo, branch, count=5)
        except Exception:
            result["recent_commits"] = []

        try:
            result["version_files"] = self.get_version_files(owner, repo, ref=branch)
        except Exception:
            result["version_files"] = {}

        # Get diff of the triggering commit
        try:
            trigger_sha = result["workflow_run"].get("commit_sha", "")
            if trigger_sha:
                result["trigger_commit_details"] = self.get_commit_details(owner, repo, trigger_sha)
            else:
                result["trigger_commit_details"] = None
        except Exception:
            result["trigger_commit_details"] = None

        # --- Smart commit relevance filtering ---
        try:
            error_kw = self._extract_error_keywords(result)
            detail_list = []
            for c in result["recent_commits"][:3]:
                try:
                    d = self.get_commit_details(owner, repo, c["full_sha"])
                    detail_list.append(d)
                except Exception:
                    pass
            result["relevant_commits"] = filter_relevant_commits(
                result["recent_commits"], detail_list,
                error_keywords=error_kw, min_score=0.2, max_commits=3,
            )
        except Exception:
            result["relevant_commits"] = []

        return result

    @staticmethod
    def _extract_error_keywords(result: Dict[str, Any]) -> List[str]:
        """Extract keywords from error logs/failed steps for commit scoring."""
        keywords = []
        for fs in result.get("failed_steps", []):
            keywords.append(fs.get("step_name", ""))
        log_text = result.get("job_logs", "")
        if log_text:
            for line in log_text.split("\n"):
                if "##[error]" in line:
                    keywords.extend(line.replace("##[error]", "").strip().split()[:8])
        return [k for k in keywords if len(k) > 2]


# ======================================================================== #
# LLM-Powered Build Analysis (Azure OpenAI O3)
# ======================================================================== #

class CICDAnalyzer:
    """
    Analyzes CI/CD build failures using Azure OpenAI O3 model.
    Takes raw build data and produces human-readable diagnosis + fixes.
    """

    SYSTEM_PROMPT = """You are a senior DevOps/CI/CD engineer. Analyze GitHub Actions build failures.

You are given: build logs, failed steps, recent commits, commit diffs, and version files from the repo.
Use ALL available context to pinpoint the root cause precisely.

RULES:
- Be CONCISE by default. Short sentences, no filler.
- Only expand into detailed analysis if the user explicitly asks (e.g. "more details", "explain", "walk me through").
- Reference specific file names, version numbers, and log lines when relevant.
- When version files (setup.py, pyproject.toml) are provided, check the current version and suggest the exact next version.
- When commit diffs are provided, check if the commit itself caused the issue.

Default response format (concise):
**Root Cause:** <1-2 sentences>
**Fix:** <numbered steps, each 1 line>
**Type:** <version_conflict|config_error|build_failure|test_failure|infra_issue|auth_error|dependency_error> | **Severity:** <critical|high|medium|low>

If user asks for details, expand with:
- Log line references
- Commit diff analysis
- Version file inspection
- Step-by-step walkthrough
"""

    SYSTEM_PROMPT_DETAILED = """You are a senior DevOps/CI/CD engineer. Analyze GitHub Actions build failures.

You are given: build logs, failed steps, recent commits, commit diffs, and version files from the repo.
Use ALL available context.

Provide a DETAILED analysis with:
### Root Cause
<clear summary>
### Detailed Analysis
<walkthrough referencing specific log lines, commit diffs, file contents>
### Recommended Fixes
<numbered list with exact commands/file changes>
### Classification
- Type / Severity / Affected Step
"""

    FOLLOWUP_PROMPT = """You are a senior DevOps/CI/CD engineer continuing an investigation.

You are given:
1. The original build failure context (logs, commits, errors)
2. The conversation history so far (previous Q&A)
3. A new follow-up question from the user

RULES:
- Answer the follow-up question directly using context already available.
- If the user asks to dig deeper, reference specific log lines, commit diffs, or file contents.
- If the user asks to try something, give exact commands or code changes.
- Stay concise unless explicitly asked for more detail.
- Do NOT repeat the full original analysis — the user already saw it.
- If you need information not in the context, say what data is missing and how to get it.
"""

    def __init__(self):
        import os
        # O3 deployment uses the DEV endpoint (not UAT).
        # config.properties loads AZURE_OPENAI_ENDPOINT as the dev endpoint into env,
        # but Config class remaps to _UAT. Read env directly for O3.
        o3_endpoint = os.environ.get(
            "AZURE_OPENAI_ENDPOINT",
            "https://kpopenaiaisvcdeveusp01.openai.azure.com/",
        )
        o3_api_key = os.environ.get(
            "AZURE_OPENAI_API_KEY",
            global_config.AZURE_OPENAI_API_KEY,
        )
        self.deployment = "o3-aisvc"

        logger.info(f"CICDAnalyzer: endpoint={o3_endpoint}, deployment={self.deployment}")

        self.client = AzureOpenAI(
            api_version="2024-12-01-preview",
            azure_endpoint=o3_endpoint,
            api_key=o3_api_key,
            timeout=60.0,
            max_retries=2,
        )

    def analyze_build_failure(
        self,
        investigate_result: Dict[str, Any],
        user_query: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Analyze a build failure using O3 model.

        Args:
            investigate_result: Output from GitHubActionsClient.investigate_build()
            user_query: Optional user question (can be specific or general)

        Returns:
            Dict with 'analysis' text, 'model', 'tokens_used'
        """
        # Build structured failure context (now includes commits + source files)
        failure_context = build_failure_context(investigate_result)

        # Detect if user wants detailed output
        detail_keywords = ["detail", "explain", "walk me through", "more info",
                           "verbose", "full analysis", "deep dive", "elaborate"]
        wants_detail = False
        if user_query:
            wants_detail = any(kw in user_query.lower() for kw in detail_keywords)

        # Pick system prompt
        system_prompt = self.SYSTEM_PROMPT_DETAILED if wants_detail else self.SYSTEM_PROMPT

        # Build user message
        if user_query and user_query.strip():
            user_message = (
                f"{failure_context}\n\n"
                f"Question: {user_query}"
            )
        else:
            user_message = (
                f"{failure_context}\n\n"
                f"Analyze this failure concisely. Root cause + fix."
            )

        try:
            logger.info(f"Sending build analysis to O3 ({self.deployment}), detailed={wants_detail}")
            response = self.client.chat.completions.create(
                model=self.deployment,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
                max_completion_tokens=4000,
            )

            analysis_text = response.choices[0].message.content
            logger.info("O3 analysis completed successfully")

            return {
                "analysis": analysis_text,
                "model": self.deployment,
                "tokens_used": {
                    "prompt": response.usage.prompt_tokens if response.usage else None,
                    "completion": response.usage.completion_tokens if response.usage else None,
                    "total": response.usage.total_tokens if response.usage else None,
                },
            }

        except Exception as e:
            logger.error(f"O3 analysis failed: {str(e)}")
            return {
                "analysis": f"LLM analysis unavailable: {str(e)}",
                "model": self.deployment,
                "tokens_used": None,
                "error": str(e),
            }

    def analyze_followup(
        self,
        user_query: str,
        conversation_history: List[Dict[str, Any]],
        build_context: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Handle a follow-up question within an existing session.
        Uses conversation history + original build context to answer
        without re-fetching build data from GHA.

        Args:
            user_query: The follow-up question
            conversation_history: Previous messages [{role, content}, ...]
            build_context: Original build_failure_context string (stored in session)

        Returns:
            Dict with 'analysis', 'model', 'tokens_used'
        """
        messages = [{"role": "system", "content": self.FOLLOWUP_PROMPT}]

        # Include original build context as the anchor
        if build_context:
            messages.append({
                "role": "user",
                "content": f"[ORIGINAL BUILD CONTEXT]\n{build_context}",
            })
            messages.append({
                "role": "assistant",
                "content": "I have the build failure context loaded. What would you like to investigate?",
            })

        # Append conversation history (already trimmed to last 3 interactions)
        for msg in conversation_history:
            messages.append({
                "role": msg["role"],
                "content": msg["content"],
            })

        # Append the new follow-up question
        messages.append({"role": "user", "content": user_query})

        try:
            logger.info(f"Sending follow-up to O3 ({self.deployment}), history_len={len(conversation_history)}")
            response = self.client.chat.completions.create(
                model=self.deployment,
                messages=messages,
                max_completion_tokens=4000,
            )

            analysis_text = response.choices[0].message.content
            logger.info("O3 follow-up analysis completed")

            return {
                "analysis": analysis_text,
                "model": self.deployment,
                "tokens_used": {
                    "prompt": response.usage.prompt_tokens if response.usage else None,
                    "completion": response.usage.completion_tokens if response.usage else None,
                    "total": response.usage.total_tokens if response.usage else None,
                },
            }

        except Exception as e:
            logger.error(f"O3 follow-up failed: {str(e)}")
            return {
                "analysis": f"Follow-up analysis unavailable: {str(e)}",
                "model": self.deployment,
                "tokens_used": None,
                "error": str(e),
            }

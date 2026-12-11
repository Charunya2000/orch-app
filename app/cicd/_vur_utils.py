"""
Vulnerability Analysis Utilities for CI/CD module.

Provides:
  - RepoPackageScanner        : Scan dependency files from GitHub repos (Python + Node)
  - VulnerabilityJiraClient   : Fetch issues from bugtrack.appsec.kp.org
  - parse_severity            : Extract CVEs + CVSS scores from HEALTES-style descriptions
  - VulnerabilityAnalyzer     : LLM-powered analysis (Azure OpenAI) with follow-up chat support
"""

import base64
import json
import re
import logging
from typing import Dict, Any, List, Optional, Tuple
from packaging.version import Version, InvalidVersion

import requests
from openai import AzureOpenAI

from app.config import Config

logger = logging.getLogger(__name__)
global_config = Config()


# ─────────────────────────────────────────────────────────────────────────────
# GitHub Enterprise client for reading repo files
# ─────────────────────────────────────────────────────────────────────────────

def _gh_headers() -> dict:
    return {
        "Authorization": f"Bearer {global_config.GITHUB_ENTERPRISE_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _gh_base() -> str:
    return (global_config.GITHUB_ENTERPRISE_URL or "https://github.kp.org/api/v3").rstrip("/")


def _gh_get_file(owner: str, repo: str, path: str, ref: str = "main") -> Optional[str]:
    """Fetch a single file from GitHub Enterprise. Returns decoded text or None."""
    url = f"{_gh_base()}/repos/{owner}/{repo}/contents/{path}?ref={ref}"
    try:
        resp = requests.get(url, headers=_gh_headers(), timeout=15)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        data = resp.json()
        if data.get("encoding") == "base64":
            return base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        return data.get("content", "")
    except Exception as exc:
        logger.debug(f"Could not fetch {owner}/{repo}/{path}: {exc}")
        return None


def _parse_repo_url(repo_url: str) -> Tuple[str, str]:
    """
    Parse a GitHub Enterprise URL to (owner, repo).
    Supports:
      https://github.kp.org/HPTS/orchestration-app-api
      https://github.kp.org/HPTS/orchestration-app-api/tree/main
      HPTS/orchestration-app-api  (shorthand)
    """
    # Strip trailing slashes and .git
    repo_url = repo_url.rstrip("/").removesuffix(".git")

    # Shorthand: owner/repo
    if "/" in repo_url and "://" not in repo_url:
        parts = repo_url.split("/")
        return parts[0], parts[1]

    # Full URL
    m = re.match(r"https?://[^/]+/([^/]+)/([^/]+)", repo_url)
    if m:
        return m.group(1), m.group(2)

    raise ValueError(f"Cannot parse repo URL: {repo_url}")


# ─────────────────────────────────────────────────────────────────────────────
# RepoPackageScanner — enterprise-level, Python + Node
# ─────────────────────────────────────────────────────────────────────────────

# Dependency files to look for, in priority order
_PYTHON_DEP_FILES = [
    "requirements.txt",
    "requirements.in",
    "setup.py",
]

_NODE_DEP_FILES = [
    "package.json",
]

_GENERIC_FILES = [
    "Dockerfile",
    "pipeline.json",
]


def _parse_requirements_txt(content: str) -> Dict[str, str]:
    """Parse requirements.txt / requirements.in → {package: version}."""
    pkgs: Dict[str, str] = {}
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        # Handle pip-compile comments:  "pkg==1.0  # via ..."
        line = line.split("#")[0].strip()
        # pkg==1.0 | pkg>=1.0 | pkg~=1.0
        m = re.match(r'^([a-zA-Z0-9_][a-zA-Z0-9._-]*)\s*([=<>~!]+)\s*([^\s,;]+)', line)
        if m:
            name = m.group(1).lower().replace("-", "_")
            pkgs[name] = f"{m.group(2)}{m.group(3)}"
        elif re.match(r'^[a-zA-Z0-9_]', line):
            # bare package name (no version pin)
            name = line.split("[")[0].strip().lower().replace("-", "_")
            pkgs[name] = "unpinned"
    return pkgs


def _parse_pyproject_toml(content: str) -> Dict[str, str]:
    """Best-effort parse of pyproject.toml dependencies without tomllib."""
    pkgs: Dict[str, str] = {}
    in_deps = False
    for line in content.splitlines():
        stripped = line.strip()
        if stripped in ("dependencies = [", "[project.dependencies]", "install_requires = ["):
            in_deps = True
            continue
        if in_deps and stripped.startswith("]"):
            in_deps = False
            continue
        if in_deps:
            # "langchain>=0.3.0",
            m = re.search(r'"([a-zA-Z0-9_][a-zA-Z0-9._-]*)\s*([=<>~!]+)\s*([^"]+)"', stripped)
            if m:
                pkgs[m.group(1).lower().replace("-", "_")] = f"{m.group(2)}{m.group(3)}"
    return pkgs


def _parse_package_json(content: str) -> Dict[str, str]:
    """Parse package.json → merged dependencies + devDependencies."""
    pkgs: Dict[str, str] = {}
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return pkgs
    for section in ("dependencies", "devDependencies", "peerDependencies"):
        for name, ver in (data.get(section) or {}).items():
            pkgs[name.lower()] = ver
    return pkgs


def _parse_package_lock_json(content: str) -> Dict[str, str]:
    """Parse package-lock.json for resolved versions (npm v2/v3 lockfile)."""
    pkgs: Dict[str, str] = {}
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return pkgs
    # npm v2+ uses "packages" at root level
    packages = data.get("packages") or data.get("dependencies") or {}
    for key, info in packages.items():
        name = key.split("node_modules/")[-1] if "node_modules/" in key else key
        if name and isinstance(info, dict):
            ver = info.get("version", "")
            if ver:
                pkgs[name.lower()] = f"=={ver}"
    return pkgs


class RepoPackageScanner:
    """
    Scan dependency files from a GitHub Enterprise repo.
    Auto-detects Python vs Node and parses version pins.
    """

    def __init__(self, repo_url: str, branch: str = "main"):
        self.owner, self.repo = _parse_repo_url(repo_url)
        self.branch = branch

    def scan(self) -> Dict[str, Any]:
        """
        Scan the repo for dependency files. Returns:
        {
            "repo": "HPTS/orchestration-app-api",
            "branch": "main",
            "ecosystem": "python" | "node" | "mixed" | "unknown",
            "dep_files_found": ["requirements.txt", ...],
            "packages": {"langchain": "==0.3.14", ...},
            "raw_files": {"requirements.txt": "...full content..."},
        }
        """
        result: Dict[str, Any] = {
            "repo":            f"{self.owner}/{self.repo}",
            "branch":          self.branch,
            "ecosystem":       "unknown",
            "dep_files_found": [],
            "packages":        {},
            "raw_files":       {},
        }

        python_found = False
        node_found   = False

        # Scan Python dep files
        for fname in _PYTHON_DEP_FILES:
            content = _gh_get_file(self.owner, self.repo, fname, self.branch)
            if content:
                result["dep_files_found"].append(fname)
                result["raw_files"][fname] = content
                python_found = True

                if fname.endswith(".txt") or fname.endswith(".in"):
                    pkgs = _parse_requirements_txt(content)
                elif fname == "pyproject.toml":
                    pkgs = _parse_pyproject_toml(content)
                else:
                    pkgs = {}

                # Merge — later files don't overwrite earlier ones
                for name, ver in pkgs.items():
                    if name not in result["packages"]:
                        result["packages"][name] = ver

        # Scan Node dep files
        for fname in _NODE_DEP_FILES:
            content = _gh_get_file(self.owner, self.repo, fname, self.branch)
            if content:
                result["dep_files_found"].append(fname)
                result["raw_files"][fname] = content
                node_found = True

                if fname == "package.json":
                    pkgs = _parse_package_json(content)
                elif fname == "package-lock.json":
                    pkgs = _parse_package_lock_json(content)
                else:
                    pkgs = {}

                for name, ver in pkgs.items():
                    if name not in result["packages"]:
                        result["packages"][name] = ver

        # Scan generic files (Dockerfile, pipeline.json) — no package parsing
        for fname in _GENERIC_FILES:
            content = _gh_get_file(self.owner, self.repo, fname, self.branch)
            if content:
                result["dep_files_found"].append(fname)
                result["raw_files"][fname] = content

        # Classify ecosystem
        if python_found and node_found:
            result["ecosystem"] = "mixed"
        elif python_found:
            result["ecosystem"] = "python"
        elif node_found:
            result["ecosystem"] = "node"

        return result


def check_package_status(
    packages: Dict[str, str],
    cve_package_name: str,
    fixed_version: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Check if a vulnerable package exists in the repo and whether it's
    already been upgraded past the fix version.

    Args:
        packages:         {name: version_specifier} from RepoPackageScanner
        cve_package_name: Package name mentioned in the CVE
        fixed_version:    Known safe version (e.g. "1.23.0")

    Returns:
        {"found": bool, "installed_version": str, "already_fixed": bool, "detail": str}
    """
    normalized = cve_package_name.lower().replace("-", "_")
    installed = packages.get(normalized)

    if not installed:
        return {
            "found": False,
            "installed_version": None,
            "already_fixed": None,
            "detail": f"Package '{cve_package_name}' not found in repo dependencies",
        }

    # Extract pinned version number
    ver_match = re.search(r'[\d][.\d]*[\d]', installed)
    if not ver_match:
        return {
            "found": True,
            "installed_version": installed,
            "already_fixed": None,
            "detail": f"Installed: {installed} (cannot determine exact version for comparison)",
        }

    installed_ver = ver_match.group()

    if not fixed_version:
        return {
            "found": True,
            "installed_version": installed_ver,
            "already_fixed": None,
            "detail": f"Installed: {installed_ver} (no fixed version known for comparison)",
        }

    try:
        is_fixed = Version(installed_ver) >= Version(fixed_version)
    except InvalidVersion:
        is_fixed = None

    if is_fixed:
        detail = f"✅ Already fixed — installed {installed_ver} >= fix {fixed_version}"
    elif is_fixed is False:
        detail = f"⚠️ Vulnerable — installed {installed_ver} < fix {fixed_version}"
    else:
        detail = f"Installed: {installed_ver}, fix: {fixed_version} (could not compare)"

    return {
        "found": True,
        "installed_version": installed_ver,
        "already_fixed": is_fixed,
        "detail": detail,
    }

# ─────────────────────────────────────────────────────────────────────────────
# JIRA / Bugtrack Constants
# Token and base JIRA URL are loaded from Config (env / config.properties).
# Bugtrack URL is not yet in config.properties, so kept here as a fallback.
# ─────────────────────────────────────────────────────────────────────────────

def _get_headers(use_bugtrack: bool = True) -> dict:
    """Build JIRA auth headers from Config. Bugtrack and jira-aes use different tokens."""
    token = global_config.BUGTRACK_TOKEN if use_bugtrack else global_config.JIRA_TOKEN
    return {
        "Authorization": f"Bearer {token}",
        "Accept":        "application/json",
        "Content-Type":  "application/json",
    }


def _get_base_url(use_bugtrack: bool) -> str:
    """Return the appropriate JIRA base URL."""
    return global_config.BUGTRACK_BASE_URL if use_bugtrack else global_config.JIRA_BASE_URL


# ─────────────────────────────────────────────────────────────────────────────
# Severity helpers
# ─────────────────────────────────────────────────────────────────────────────

def _cvss_to_level(score: float) -> str:
    """Map a CVSS numeric score to a severity label."""
    if score >= 9.0:
        return "Critical"
    if score >= 7.0:
        return "High"
    if score >= 4.0:
        return "Medium"
    if score >= 0.1:
        return "Low"
    return "Informational"


def parse_severity(description: str) -> Dict[str, Any]:
    """
    Parse CVEs and CVSS severity scores from a HEALTES-style vulnerability description.

    Expected patterns inside description:
        Reference:CVE-2022-27943 Status:Open
        Severity:5.5 Category:Low

    Returns:
        {
            "cves":            ["CVE-2022-27943", ...],
            "cve_count":       1,
            "max_score":       5.5,
            "max_level":       "Medium",
            "scores":          [{"cve": "CVE-...", "score": 5.5, "level": "Medium", "category": "Low"}],
        }
    """
    if not description:
        return {"cves": [], "cve_count": 0, "max_score": 0.0, "max_level": "Unknown", "scores": []}

    desc_str = str(description)

    cve_pattern      = re.compile(r'Reference:(CVE-[\w-]+|GHSA-[\w-]+|PRISMA-[\w-]+)\s+Status:\w+', re.IGNORECASE)
    severity_pattern = re.compile(r'Severity:([\d.]+)\s+Category:(\w[\w ]*)', re.IGNORECASE)

    cve_matches      = cve_pattern.findall(desc_str)
    severity_matches = severity_pattern.findall(desc_str)

    # Build per-CVE score list (pair by position)
    scores = []
    for i, (cve) in enumerate(cve_matches):
        score    = float(severity_matches[i][0]) if i < len(severity_matches) else 0.0
        category = severity_matches[i][1].strip() if i < len(severity_matches) else "Unknown"
        scores.append({
            "cve":      cve,
            "score":    score,
            "level":    _cvss_to_level(score),
            "category": category,
        })

    max_score = max((s["score"] for s in scores), default=0.0)

    return {
        "cves":      cve_matches,
        "cve_count": len(cve_matches),
        "max_score": max_score,
        "max_level": _cvss_to_level(max_score),
        "scores":    scores,
    }


# ─────────────────────────────────────────────────────────────────────────────
# JIRA Client
# ─────────────────────────────────────────────────────────────────────────────

class VulnerabilityJiraClient:
    """Thin JIRA/Bugtrack client focused on vulnerability data."""

    def __init__(self, use_bugtrack: bool = True):
        self.use_bugtrack = use_bugtrack
        self.base_url = _get_base_url(use_bugtrack)

    # ------------------------------------------------------------------
    # Project-level summary (no full description — dashboard use)
    # ------------------------------------------------------------------

    def get_project_summary(
        self,
        project_key: str,
        max_results: int = 200,
        status_filter: str = "open",
    ) -> Dict[str, Any]:
        """
        Fetch open (or all) issues for a project, grouped by component.
        Each issue entry contains key, summary, status, priority, assignee,
        dates, and parsed severity info extracted from the description.
        Description itself is NOT included in the output.
        """
        jql = f'project = "{project_key}"'
        if status_filter:
            status_map = {"open": "Open", "closed": "Closed", "resolved": "Resolved"}
            jql += f' AND status = "{status_map.get(status_filter.lower(), status_filter)}"'
        jql += " ORDER BY created DESC"

        payload = {
            "jql":        jql,
            "maxResults": max_results,
            "fields": [
                "key", "summary", "description", "status", "priority",
                "components", "labels", "issuetype",
                "assignee", "reporter", "created", "updated",
            ],
        }

        try:
            resp = requests.post(
                f"{self.base_url}/search",
                data=json.dumps(payload),
                headers=_get_headers(self.use_bugtrack),
                timeout=30,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            return {"error": str(exc), "project_key": project_key}

        data       = resp.json()
        raw_issues = data.get("issues", [])
        total      = data.get("total", 0)

        component_map: Dict[str, Any] = {}

        for raw in raw_issues:
            fields = raw.get("fields", {})
            desc   = str(fields.get("description") or "")
            sev    = parse_severity(desc)

            issue = {
                "key":         raw.get("key"),
                "summary":     fields.get("summary", "N/A"),
                "status":      (fields.get("status") or {}).get("name", "N/A"),
                "priority":    (fields.get("priority") or {}).get("name", "N/A"),
                "issue_type":  (fields.get("issuetype") or {}).get("name", "N/A"),
                "assignee":    (fields.get("assignee") or {}).get("displayName", "Unassigned"),
                "reporter":    (fields.get("reporter") or {}).get("displayName", "N/A"),
                "labels":      fields.get("labels", []),
                "created":     fields.get("created", "N/A"),
                "updated":     fields.get("updated", "N/A"),
                # Severity (extracted, description omitted)
                "cve_count":   sev["cve_count"],
                "cves":        sev["cves"],
                "max_severity_score": sev["max_score"],
                "max_severity_level": sev["max_level"],
            }

            components = fields.get("components") or []
            if not components:
                buckets = ["No Component"]
            else:
                buckets = [c.get("name", "Unknown") for c in components]

            for comp in buckets:
                if comp not in component_map:
                    component_map[comp] = {
                        "issues":     [],
                        "count":      0,
                        "statuses":   {},
                        "priorities": {},
                        "severity_breakdown": {
                            "Critical": 0, "High": 0, "Medium": 0,
                            "Low": 0, "Informational": 0, "Unknown": 0,
                        },
                    }
                component_map[comp]["issues"].append(issue)
                component_map[comp]["count"] += 1

                st  = issue["status"]
                pri = issue["priority"]
                lvl = issue["max_severity_level"]

                component_map[comp]["statuses"][st]   = component_map[comp]["statuses"].get(st, 0) + 1
                component_map[comp]["priorities"][pri] = component_map[comp]["priorities"].get(pri, 0) + 1
                component_map[comp]["severity_breakdown"][lvl] = \
                    component_map[comp]["severity_breakdown"].get(lvl, 0) + 1

        result: Dict[str, Any] = {
            "_metadata": {
                "total_issues":    total,
                "fetched_issues":  len(raw_issues),
                "project_key":     project_key,
                "status_filter":   status_filter or "all",
                "components_count": len(component_map),
                "component_names": list(component_map.keys()),
            }
        }
        result.update(component_map)
        return result

    # ------------------------------------------------------------------
    # Single-issue detail (for AI analysis)
    # ------------------------------------------------------------------

    def get_issue_detail(self, issue_key: str) -> Dict[str, Any]:
        """
        Fetch complete details for a single issue including full description,
        all custom fields, and parsed severity info.
        """
        url = f"{self.base_url}/issue/{issue_key}"
        try:
            resp = requests.get(url, headers=_get_headers(self.use_bugtrack), timeout=15)
            resp.raise_for_status()
        except requests.RequestException as exc:
            return {"error": str(exc), "key": issue_key}

        data   = resp.json()
        fields = data.get("fields", {})
        desc   = str(fields.get("description") or "")
        sev    = parse_severity(desc)

        return {
            "key":         data.get("key", issue_key),
            "summary":     fields.get("summary", "N/A"),
            "description": desc,
            "status":      (fields.get("status") or {}).get("name", "N/A"),
            "priority":    (fields.get("priority") or {}).get("name", "N/A"),
            "issue_type":  (fields.get("issuetype") or {}).get("name", "N/A"),
            "components":  [c.get("name") for c in (fields.get("components") or [])],
            "labels":      fields.get("labels", []),
            "assignee":    (fields.get("assignee") or {}).get("displayName", "Unassigned"),
            "reporter":    (fields.get("reporter") or {}).get("displayName", "N/A"),
            "created":     fields.get("created", "N/A"),
            "updated":     fields.get("updated", "N/A"),
            # Parsed severity
            "cve_count":          sev["cve_count"],
            "cves":               sev["cves"],
            "max_severity_score": sev["max_score"],
            "max_severity_level": sev["max_level"],
            "severity_detail":    sev["scores"],
        }


# ─────────────────────────────────────────────────────────────────────────────
# LLM Analyzer
# ─────────────────────────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """You are a senior package security engineer and developer expert.
Your role is to analyze software vulnerabilities across Python and Node.js ecosystems
and provide clear, actionable remediation guidance for enterprise applications.

## Analysis Depth (by severity)

**Critical / High (CVSS ≥ 7.0)** — In-depth analysis:
- Full vulnerability explanation, attack vectors, and exploit likelihood
- Business impact assessment (data exposure, service disruption, compliance)
- Exact upgrade path with version numbers and dependency cascade analysis
- Breaking changes, migration notes, and rollback plan
- Testing strategy (unit, integration, security regression)

**Medium (CVSS 4.0–6.9)** — Moderate analysis:
- Summary of vulnerability and affected functionality
- Recommended upgrade version(s) + dependency notes
- Key breaking changes if any

**Low / Informational (CVSS < 4.0)** — Brief:
- One-line summary + recommended version

## Key Behaviors
- If repo dependency data is provided, CHECK first whether the fix is already applied.
  Flag issues that are already resolved so teams don't waste effort.
- Consider transitive dependencies and version conflicts (e.g., upgrading package A
  may require upgrading package B due to shared dependency C).
- Reference NVD (nvd.nist.gov), GitHub Security Advisories, Snyk DB, or OSV.dev
  for additional context when the JIRA description is sparse.
- For Python: consider pip dependency resolution, virtual environment impacts.
- For Node/npm: consider peer dependencies, lockfile implications.
- Be CONCISE by default. Only expand if user explicitly asks for detail.
- Always reference CVE IDs explicitly.
- Use structured sections with markdown headers."""


def _build_issue_context(
    issue_detail: Dict[str, Any],
    repo_scan: Optional[Dict[str, Any]] = None,
) -> str:
    """Format an issue detail dict + optional repo scan into a compact string for the LLM."""
    cve_list = ", ".join(issue_detail.get("cves", [])) or "None identified"
    sev_lines = []
    for s in issue_detail.get("severity_detail", []):
        sev_lines.append(
            f"  {s['cve']}: CVSS {s['score']} ({s['level']}) — Category: {s['category']}"
        )
    sev_block = "\n".join(sev_lines) or "  No severity data parsed"

    ctx = f"""=== VULNERABILITY ISSUE: {issue_detail.get('key')} ===
Summary : {issue_detail.get('summary')}
Status  : {issue_detail.get('status')}
Type    : {issue_detail.get('issue_type')}
Component: {', '.join(issue_detail.get('components', [])) or 'N/A'}
Assignee: {issue_detail.get('assignee')}
Created : {issue_detail.get('created')}
Updated : {issue_detail.get('updated')}

CVEs    : {cve_list}
Max Severity: {issue_detail.get('max_severity_level')} ({issue_detail.get('max_severity_score')})
Severity Detail:
{sev_block}

Full Description:
{issue_detail.get('description', 'N/A')}
"""

    # Append repo package context if available
    if repo_scan and repo_scan.get("packages"):
        ctx += f"\n=== REPO DEPENDENCY CONTEXT: {repo_scan.get('repo', 'N/A')} ===\n"
        ctx += f"Ecosystem: {repo_scan.get('ecosystem', 'unknown')}\n"
        ctx += f"Branch   : {repo_scan.get('branch', 'main')}\n"
        ctx += f"Files    : {', '.join(repo_scan.get('dep_files_found', []))}\n"

        # Show relevant packages (those matching CVE package names or all if few)
        pkgs = repo_scan["packages"]
        cves = issue_detail.get("cves", [])
        summary = issue_detail.get("summary", "").lower()

        # Try to identify affected package names from summary/description
        relevant_shown = False
        for pkg_name, pkg_ver in sorted(pkgs.items()):
            # Show package if it appears in the issue summary or description
            if any(pkg_name in (issue_detail.get("description") or "").lower()
                   for _ in [1]) or pkg_name in summary:
                ctx += f"  📦 {pkg_name} {pkg_ver}  ← POTENTIALLY AFFECTED\n"
                relevant_shown = True

        if not relevant_shown:
            # Show total count + first 20 for general context
            ctx += f"Total packages: {len(pkgs)}\n"
            for i, (name, ver) in enumerate(sorted(pkgs.items())):
                if i >= 20:
                    ctx += f"  ... and {len(pkgs) - 20} more\n"
                    break
                ctx += f"  {name} {ver}\n"
        else:
            ctx += f"(Total packages in repo: {len(pkgs)})\n"

        # If check_package_status results are attached
        pkg_status = repo_scan.get("_package_status")
        if pkg_status:
            ctx += f"\n=== PACKAGE STATUS CHECK ===\n"
            for ps in pkg_status:
                ctx += f"  {ps['detail']}\n"

    return ctx


class VulnerabilityAnalyzer:
    """Azure OpenAI-powered vulnerability analysis with conversation support."""

    def __init__(self):
        self._client = AzureOpenAI(
            azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
            api_key=global_config.AZURE_OPENAI_API_KEY,
            api_version="2024-12-01-preview",  # o3 requires >= 2024-12-01-preview
        )
        self._model = getattr(global_config, "DEPLOYMENT_NAME_O3", "o3-aisvc")

    # ------------------------------------------------------------------

    def analyze_vulnerability(
        self,
        issue_detail: Dict[str, Any],
        user_query: Optional[str] = None,
        repo_scan: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        New analysis: analyze a vulnerability issue from scratch.

        Args:
            issue_detail: Full issue dict from VulnerabilityJiraClient.get_issue_detail()
            user_query:   Optional specific question from the user
            repo_scan:    Optional repo dependency scan from RepoPackageScanner.scan()

        Returns:
            {"analysis": str, "model": str, "tokens_used": dict, "issue_context": str}
        """
        issue_ctx = _build_issue_context(issue_detail, repo_scan=repo_scan)

        # Severity-aware default prompt
        severity = issue_detail.get("max_severity_level", "Medium")
        if not user_query:
            if severity in ("Critical", "High"):
                depth_hint = "Provide an IN-DEPTH analysis with full upgrade path, dependency cascade, breaking changes, and testing strategy."
            elif severity == "Medium":
                depth_hint = "Provide a moderate analysis — summary, upgrade version, and key dependency notes."
            else:
                depth_hint = "Provide a brief analysis — one-line summary and recommended version."
        else:
            depth_hint = None

        if user_query and depth_hint:
            user_content = f"{issue_ctx}\n\n{depth_hint}\n\nUser question: {user_query}"
        elif user_query:
            user_content = f"{issue_ctx}\n\nUser question: {user_query}"
        elif depth_hint:
            user_content = f"{issue_ctx}\n\n{depth_hint}"
        else:
            user_content = f"{issue_ctx}\n\nPlease provide a vulnerability analysis and fix recommendation."

        # Adjust max_tokens based on severity
        max_tokens = 3000 if severity in ("Critical", "High") else 1500 if severity == "Medium" else 600

        # Adjust max_tokens based on severity
        max_tokens = 3000 if severity in ("Critical", "High") else 1500 if severity == "Medium" else 600

        messages = [
            {"role": "system",  "content": _SYSTEM_PROMPT},
            {"role": "user",    "content": user_content},
        ]

        try:
            resp = self._client.chat.completions.create(
                model=self._model,
                messages=messages,
                max_completion_tokens=max_tokens,
            )
            analysis = resp.choices[0].message.content
            return {
                "analysis": analysis,
                "model": self._model,
                "tokens_used": {
                    "prompt":     resp.usage.prompt_tokens,
                    "completion": resp.usage.completion_tokens,
                    "total":      resp.usage.total_tokens,
                },
                "issue_context": issue_ctx,
            }
        except Exception as exc:
            logger.error(f"LLM analysis failed: {exc}")
            return {"error": str(exc), "analysis": None}

    # ------------------------------------------------------------------

    def analyze_followup(
        self,
        user_query: str,
        conversation_history: List[Dict[str, Any]],
        issue_context: str,
    ) -> Dict[str, Any]:
        """
        Follow-up conversation for an already-analyzed vulnerability.

        Args:
            user_query:           The new user message
            conversation_history: List of {role, content} message dicts from MongoDB
            issue_context:        The original issue context string (stored at session start)

        Returns:
            {"analysis": str, "model": str, "tokens_used": dict}
        """
        # Build message chain: system → issue context → history → new query
        messages: List[Dict[str, str]] = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user",   "content": f"## Vulnerability Context\n{issue_context}"},
            {"role": "assistant", "content": "Understood. I have the vulnerability context. How can I help?"},
        ]

        # Append rolling conversation history
        for msg in conversation_history:
            role    = msg.get("role", "user")
            content = msg.get("content", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})

        # Append the new question
        messages.append({"role": "user", "content": user_query})

        try:
            resp = self._client.chat.completions.create(
                model=self._model,
                messages=messages,
                max_completion_tokens=2000,
            )
            analysis = resp.choices[0].message.content
            return {
                "analysis": analysis,
                "model": self._model,
                "tokens_used": {
                    "prompt":     resp.usage.prompt_tokens,
                    "completion": resp.usage.completion_tokens,
                    "total":      resp.usage.total_tokens,
                },
            }
        except Exception as exc:
            logger.error(f"LLM follow-up failed: {exc}")
            return {"error": str(exc), "analysis": None}

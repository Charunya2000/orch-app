"""
JIRA API client for RCA searches.
Handles JQL query building and result fetching.
"""

import logging
from typing import List, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import get_config

logger = logging.getLogger(__name__)


class JiraClient:
    """JIRA REST API v3 client."""

    def __init__(self):
        """Initialize JIRA client with auth."""
        config = get_config()
        self.base_url = config.JIRA_BASE_URL
        self.token = config.JIRA_TOKEN
        self.max_results = config.JIRA_MAX_RESULTS

        # Setup session with retries
        self.session = requests.Session()
        retry_strategy = Retry(
            total=3,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)

        # Auth headers
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    def search_jql(
        self,
        jql: str,
        max_results: Optional[int] = None,
        fields: Optional[List[str]] = None,
        expand: str = "changelog",
    ) -> List[dict]:
        """
        Execute JQL query against JIRA.

        Args:
            jql: JQL query string
            max_results: Max results to return
            fields: Optional list of fields to return
            expand: Jira expand parameter

        Returns:
            List of JIRA issues
        """
        if not max_results:
            max_results = self.max_results

        if fields is None:
            fields = [
                "key",
                "summary",
                "description",
                "status",
                "priority",
                "components",
                "updated",
                "assignee",
                "resolution",
            ]

        # Normalize JQL - replace newlines and multiple spaces with single space
        jql = " ".join(jql.split())

        try:
            url = f"{self.base_url}/search"
            params = {
                "jql": jql,
                "maxResults": max_results,
                "expand": expand,
                "fields": fields,
            }

            response = self.session.get(
                url,
                params=params,
                headers=self.headers,
                timeout=30,
            )

            response.raise_for_status()
            data = response.json()

            return data.get("issues", [])

        except requests.exceptions.RequestException as e:
            status_code = getattr(getattr(e, "response", None), "status_code", None)
            if status_code == 400:
                logger.warning(f"JIRA rejected JQL with 400: {e}")
            else:
                logger.error(f"JIRA search failed: {e}")
            raise

    def get_issue(self, issue_key: str) -> Optional[dict]:
        """
        Get single issue by key.

        Args:
            issue_key: Issue key (e.g., VVE-1234)

        Returns:
            JIRA issue data or None
        """
        try:
            url = f"{self.base_url}/issue/{issue_key}"
            response = self.session.get(
                url,
                headers=self.headers,
                timeout=30,
            )

            response.raise_for_status()
            return response.json()

        except requests.exceptions.RequestException as e:
            logger.error(f"Failed to fetch issue {issue_key}: {e}")
            return None

    def validate_connection(self) -> bool:
        """
        Validate JIRA connection.

        Returns:
            True if connected, False otherwise
        """
        try:
            url = f"{self.base_url}/serverInfo"
            response = self.session.get(
                url,
                headers=self.headers,
                timeout=10,
            )
            response.raise_for_status()
            return True
        except requests.exceptions.RequestException as e:
            logger.error(f"JIRA connection failed: {e}")
            return False

    def get_current_user(self) -> Optional[dict]:
        """
        Get current authenticated user.

        Returns:
            User info or None
        """
        try:
            url = f"{self.base_url}/myself"
            response = self.session.get(
                url,
                headers=self.headers,
                timeout=10,
            )
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException as e:
            logger.error(f"Failed to fetch current user: {e}")
            return None


def get_jira_client() -> JiraClient:
    """Get singleton JIRA client instance."""
    if not hasattr(get_jira_client, "_instance"):
        get_jira_client._instance = JiraClient()
    return get_jira_client._instance

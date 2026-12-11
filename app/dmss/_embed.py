import time
import random
import httpx
import logging
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit, urlunsplit

from app.config import Config

global_config = Config()
logger = logging.getLogger(__name__)

# Derive embeddings URL from completions URL
_completions_url = global_config.APP_NEXUS_COMPLETIONS_URL
nexus_embeddings_url = _completions_url.replace("/completions", "/embeddings") if _completions_url else ""
nexus_api_key = global_config.APP_STATS_API_KEY

DEFAULT_TIMEOUT = httpx.Timeout(connect=30.0, read=120.0, write=60.0, pool=60.0)
MAX_RETRIES = 3
INITIAL_BACKOFF_SECONDS = 1.5
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


def _derive_embeddings_url(completions_url: str) -> str:
    """Convert a Nexus completions URL to embeddings URL with path validation."""
    if not completions_url:
        return ""
    parts = urlsplit(completions_url)
    if not parts.path.endswith("/completions"):
        raise ValueError(
            "APP_NEXUS_COMPLETIONS_URL must end with '/completions' to derive embeddings endpoint"
        )
    embeddings_path = parts.path[: -len("/completions")] + "/embeddings"
    return urlunsplit((parts.scheme, parts.netloc, embeddings_path, parts.query, parts.fragment))


def _compute_backoff(attempt: int) -> float:
    base = INITIAL_BACKOFF_SECONDS * (2 ** (attempt - 1))
    jitter = random.uniform(0.0, 0.3 * base)
    return base + jitter


def _parse_retry_after_seconds(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        retry_at = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    wait = (retry_at - datetime.now(timezone.utc)).total_seconds()
    return max(0.0, wait)


def embed_text(
    content: str,
    nuid: str = "dmss-system",
    teamName: str = "dmss",
    assistantName: str = "DMSS",
    event: str = "dmss_index",
    sessionId: str = "dmss-session",
    model: str | None = None,
) -> list[float]:
    if not _completions_url:
        raise ValueError("Missing required config: APP_NEXUS_COMPLETIONS_URL")
    if not nexus_api_key:
        raise ValueError("Missing required config: APP_STATS_API_KEY")

    nexus_embeddings_url = _derive_embeddings_url(_completions_url)

    payload = {
        "nuid": nuid,
        "teamName": teamName,
        "assistantName": assistantName,
        "content": content,
        "event": event,
        "sessionId": sessionId,
    }
    if model:
        payload["model"] = model

    with httpx.Client(timeout=DEFAULT_TIMEOUT) as client:
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                resp = client.post(
                    nexus_embeddings_url,
                    json=payload,
                    headers={"Content-Type": "application/json", "x-api-key": nexus_api_key},
                )
                if resp.status_code in RETRYABLE_STATUSES and attempt < MAX_RETRIES:
                    if resp.status_code == 429:
                        wait = _parse_retry_after_seconds(resp) or _compute_backoff(attempt)
                    else:
                        wait = _compute_backoff(attempt)
                    logger.warning(
                        "Nexus embeddings transient HTTP %s (attempt %s/%s). Retrying in %.2fs",
                        resp.status_code,
                        attempt,
                        MAX_RETRIES,
                        wait,
                    )
                    time.sleep(wait)
                    continue

                try:
                    resp.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    logger.error(
                        "Nexus embeddings request failed: status=%s body=%s",
                        exc.response.status_code,
                        (exc.response.text or "")[:500],
                    )
                    raise
                break
            except (
                httpx.TimeoutException,
                httpx.ConnectError,
                httpx.RemoteProtocolError,
            ) as exc:
                if attempt == MAX_RETRIES:
                    logger.error(
                        "Nexus embeddings transient network/timeout failure after %s attempts: %s",
                        attempt,
                        repr(exc),
                    )
                    raise
                backoff = _compute_backoff(attempt)
                logger.warning(
                    "Nexus embeddings transient network/timeout failure (attempt %s/%s): %s. Retrying in %.2fs",
                    attempt,
                    MAX_RETRIES,
                    repr(exc),
                    backoff,
                )
                time.sleep(backoff)

    data = resp.json()
    if not isinstance(data, dict):
        raise ValueError("Unexpected Nexus embeddings response format: top-level JSON is not an object")

    # Handle standard OpenAI-style response
    items = data.get("data")
    if isinstance(items, list) and items and isinstance(items[0], dict):
        embedding = items[0].get("embedding")
        if isinstance(embedding, list):
            return embedding

    # Handle flat embedding array
    embedding = data.get("embedding")
    if isinstance(embedding, list):
        return embedding

    # Handle nested completion response
    if "completion" in data and isinstance(data["completion"], dict):
        completion = data["completion"]
        embedding = completion.get("embedding")
        if isinstance(embedding, list):
            return embedding

        completion_data = completion.get("data")
        if isinstance(completion_data, list) and completion_data and isinstance(completion_data[0], dict):
            embedding = completion_data[0].get("embedding")
        if isinstance(embedding, list):
            return embedding

    raise ValueError(f"Unexpected Nexus embeddings response format. Keys: {list(data.keys())}")

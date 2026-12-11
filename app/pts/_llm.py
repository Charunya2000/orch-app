"""Nexus completions client for PTS analysis and chat workflows."""
import asyncio
import logging
import time
from typing import Any
from uuid import uuid4

import httpx
from langchain_core.messages import AIMessage

from app.config import Config

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = httpx.Timeout(connect=30.0, read=300.0, write=60.0, pool=60.0)
INITIAL_BACKOFF_SECONDS = 2.0


def _message_to_dict(message: Any) -> dict[str, str]:
    if not hasattr(message, "content"):
        raise TypeError(f"Unsupported LLM message type: {type(message).__name__}")

    role = getattr(message, "type", None) or getattr(message, "role", None) or "user"
    role = {"human": "user", "ai": "assistant"}.get(role, role)
    return {"role": role, "content": str(message.content)}


def _extract_response_text(response_json: Any) -> str:
    if isinstance(response_json, str):
        return response_json
    if not isinstance(response_json, dict):
        return str(response_json)

    completion = response_json.get("completion")
    if isinstance(completion, str):
        return completion
    if isinstance(completion, dict):
        final_result = completion.get("final_result")
        if isinstance(final_result, str) and final_result:
            return final_result
        choices = completion.get("choices") or []
    else:
        choices = response_json.get("choices") or []

    if choices:
        content = choices[0].get("message", {}).get("content")
        if content is not None:
            return str(content)
    return str(response_json)


def _raise_for_response(response: httpx.Response) -> None:
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError:
        logger.error(
            "[PTS-LLM] HTTP %d from Nexus. Body: %s",
            response.status_code,
            (response.text or "")[:500],
        )
        raise


class NexusChatClient:
    def __init__(
        self,
        endpoint: str,
        api_key: str,
        model: str,
        temperature: float,
        max_tokens: int,
        max_retries: int,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    ) -> None:
        self.endpoint = endpoint
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.max_attempts = max(1, int(max_retries) + 1)
        self.timeout = timeout

    def _build_payload(self, messages: list[Any]) -> dict[str, Any]:
        return {
            "messages": [_message_to_dict(message) for message in messages],
            "nuid": "hpts-pts",
            "teamName": "HPTS",
            "assistantName": "PerformanceTestAnalysis",
            "event": "performance_test_analysis",
            "sessionId": str(uuid4()),
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }

    def invoke(self, messages: list[Any]) -> AIMessage:
        payload = self._build_payload(messages)
        headers = {"Content-Type": "application/json", "x-api-key": self.api_key}
        last_error = None

        for attempt in range(1, self.max_attempts + 1):
            try:
                logger.info("[PTS-LLM] Attempt %d/%d: Calling Nexus completions", attempt, self.max_attempts)
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.post(self.endpoint, json=payload, headers=headers)
                if response.status_code == 502 and attempt < self.max_attempts:
                    backoff = INITIAL_BACKOFF_SECONDS * (2 ** (attempt - 1))
                    logger.warning("[PTS-LLM] Nexus returned 502; retrying in %.1fs", backoff)
                    time.sleep(backoff)
                    continue
                _raise_for_response(response)
                return AIMessage(content=_extract_response_text(response.json()))
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                last_error = exc
                if attempt == self.max_attempts:
                    break
                backoff = INITIAL_BACKOFF_SECONDS * (2 ** (attempt - 1))
                logger.warning("[PTS-LLM] Attempt %d/%d failed (%s); retrying in %.1fs", attempt, self.max_attempts, type(exc).__name__, backoff)
                time.sleep(backoff)

        if last_error is not None:
            raise last_error
        _raise_for_response(response)
        raise RuntimeError("Nexus request failed without an HTTP response")

    async def ainvoke(self, messages: list[Any]) -> AIMessage:
        payload = self._build_payload(messages)
        headers = {"Content-Type": "application/json", "x-api-key": self.api_key}
        last_error = None

        for attempt in range(1, self.max_attempts + 1):
            try:
                logger.info("[PTS-LLM] Attempt %d/%d: Calling Nexus completions", attempt, self.max_attempts)
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(self.endpoint, json=payload, headers=headers)
                if response.status_code == 502 and attempt < self.max_attempts:
                    backoff = INITIAL_BACKOFF_SECONDS * (2 ** (attempt - 1))
                    logger.warning("[PTS-LLM] Nexus returned 502; retrying in %.1fs", backoff)
                    await asyncio.sleep(backoff)
                    continue
                _raise_for_response(response)
                return AIMessage(content=_extract_response_text(response.json()))
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                last_error = exc
                if attempt == self.max_attempts:
                    break
                backoff = INITIAL_BACKOFF_SECONDS * (2 ** (attempt - 1))
                logger.warning("[PTS-LLM] Attempt %d/%d failed (%s); retrying in %.1fs", attempt, self.max_attempts, type(exc).__name__, backoff)
                await asyncio.sleep(backoff)

        if last_error is not None:
            raise last_error
        _raise_for_response(response)
        raise RuntimeError("Nexus request failed without an HTTP response")


llm = None


def get_llm() -> NexusChatClient | None:
    """Return the shared PTS Nexus client when its endpoint is configured."""
    global llm
    if llm is not None:
        return llm

    config = Config()
    endpoint = config.APP_NEXUS_COMPLETIONS_URL
    if not endpoint or not endpoint.startswith(("http://", "https://")):
        logger.warning("PTS Nexus completions URL is not configured")
        return None

    llm = NexusChatClient(
        endpoint=endpoint,
        api_key=config.APP_STATS_API_KEY,
        model=config.DEPLOYMENT_NAME_GEN,
        temperature=getattr(config, "LLM_TEMPERATURE", 0.1),
        max_tokens=int(getattr(config, "LLM_MAX_TOKENS", 4000)),
        max_retries=int(getattr(config, "LLM_MAX_RETRIES", 2)),
    )
    return llm